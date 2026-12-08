import hmac
import logging

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from config import Settings, get_settings
from core.security import verify_meta_signature
from database import get_db
from models.orm import RawMessage
from services.alerts import AlertNotifier
from services.conversation import ConversationFlow
from services.conversation.deps import active_worker_by_phone_stmt
from services.inbox import message_body, process_message

logger = logging.getLogger(__name__)
router = APIRouter()

# Best-effort: orden conocido de los tiers de calidad de Meta, de peor a
# mejor. No está confirmado contra la documentación oficial más reciente —
# revisar antes de depender de esto en producción. Si un valor no está en
# la lista, se trata como "no degradación" (default seguro: no alertar de
# más) y se deja el valor crudo en el log para inspección manual.
_QUALITY_TIER_ORDER = [
    "TIER_NOT_SET",
    "TIER_50",
    "TIER_250",
    "TIER_1K",
    "TIER_10K",
    "TIER_100K",
    "TIER_UNLIMITED",
]

_INFORMATIONAL_FIELDS = {
    "account_alerts",
    "message_template_quality_update",
    "message_template_status_update",
    "phone_number_name_update",
}


@router.get("/webhook")
async def verify_webhook(request: Request, settings: Settings = Depends(get_settings)):
    """Handshake de suscripción de Meta — se llama una vez al registrar la
    URL del webhook en el dashboard de Meta for Developers."""
    params = request.query_params
    mode = params.get("hub.mode")
    token = params.get("hub.verify_token")
    challenge = params.get("hub.challenge")
    # Un token vacío nunca verifica, aunque el configurado también lo
    # estuviera; y la comparación es en tiempo constante.
    token_ok = bool(token) and hmac.compare_digest(
        token.encode(), settings.meta_verify_token.encode()
    )
    if mode == "subscribe" and token_ok and challenge is not None:
        return PlainTextResponse(challenge, status_code=200)
    raise HTTPException(status_code=403, detail="Verificación de webhook fallida")


@router.post("/webhook")
async def receive_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    raw_body = await request.body()
    signature = request.headers.get("X-Hub-Signature-256")
    if not verify_meta_signature(settings.meta_app_secret, raw_body, signature):
        logger.warning("Firma X-Hub-Signature-256 inválida — posible request no autorizado")
        raise HTTPException(status_code=403, detail="Firma inválida")

    payload = await request.json()
    conversation_flow: ConversationFlow = request.app.state.conversation_flow
    # Puede no estar en pruebas que solo arman el flujo de tickets.
    media_receiver = getattr(request.app.state, "media_receiver", None)
    alert_notifier: AlertNotifier = request.app.state.alert_notifier

    # Nunca asumir longitud 1 — en producción `entry` y `changes` a veces
    # traen más de un elemento (ver docs/whatsapp-webhook-reference.md).
    for entry in payload.get("entry", []) or []:
        for change in entry.get("changes", []) or []:
            field = change.get("field")
            value = change.get("value", {}) or {}
            await _dispatch_field(
                field, value, db, conversation_flow, media_receiver, alert_notifier, background_tasks
            )

    # Responder 200 rápido siempre — el trabajo pesado ya quedó en background tasks.
    return PlainTextResponse("", status_code=200)


async def _dispatch_field(
    field: str | None,
    value: dict,
    db: AsyncSession,
    conversation_flow: ConversationFlow,
    media_receiver,
    alert_notifier: AlertNotifier,
    background_tasks: BackgroundTasks,
) -> None:
    if field == "messages":
        await _handle_messages(value, db, conversation_flow, media_receiver, background_tasks)
    # Las alertas salen en segundo plano, como el resto del trabajo que sale a
    # la red: avisar no puede retrasar el 200 a Meta (decisión #11).
    elif field == "account_update":
        background_tasks.add_task(
            alert_notifier.notify, "account_update", f"event={value.get('event')}"
        )
    elif field == "phone_number_quality_update":
        _handle_quality_update(value, alert_notifier, background_tasks)
    elif field == "security":
        background_tasks.add_task(
            alert_notifier.notify, "security", f"event={value.get('event')}"
        )
    elif field in _INFORMATIONAL_FIELDS:
        logger.info("Evento informativo de Meta: field=%s value=%s", field, value)
    elif field == "calls":
        pass  # explícitamente no suscrito — ver docs/whatsapp-webhook-reference.md
    else:
        logger.info("Evento de Meta sin manejar: field=%s", field)


async def _handle_messages(
    value: dict,
    db: AsyncSession,
    conversation_flow: ConversationFlow,
    media_receiver,
    background_tasks: BackgroundTasks,
) -> None:
    for message in value.get("messages", []) or []:
        wamid = message.get("id")
        from_number = message.get("from")
        if not wamid or not from_number:
            continue  # payload incompleto — no hay nada seguro que hacer con él

        result = await db.execute(
            active_worker_by_phone_stmt(from_number)
        )
        worker = result.scalar_one_or_none()
        if worker is None:
            logger.info("Número no autorizado intentó enviar mensaje: %s", from_number)
            continue

        # Deduplicación por `wamid` en un solo paso (decisión #10, orden B7):
        # con SELECT y luego INSERT, dos entregas simultáneas del mismo
        # mensaje pasaban las dos la consulta y la segunda moría en 500 por el
        # índice único. Sin fila devuelta, ya estaba: Meta reintenta entregas
        # hasta 7 días.
        inserted = await db.execute(
            pg_insert(RawMessage)
            .values(
                worker_id=worker.id,
                wamid=wamid,
                body=message_body(message),
                payload=message,
            )
            .on_conflict_do_nothing(index_elements=[RawMessage.wamid])
            .returning(RawMessage.id)
        )
        is_new = inserted.scalar_one_or_none() is not None
        await db.commit()
        if not is_new:
            continue

        # La fila queda sin `processed_at` hasta que `process_message`
        # termina: si el proceso cae antes, el arranque la reprocesa.
        background_tasks.add_task(
            process_message, from_number, message, conversation_flow, media_receiver
        )


def _handle_quality_update(
    value: dict, alert_notifier: AlertNotifier, background_tasks: BackgroundTasks
) -> None:
    old_limit = value.get("old_limit")
    current_limit = value.get("current_limit")
    if _is_tier_degradation(old_limit, current_limit):
        background_tasks.add_task(
            alert_notifier.notify,
            "phone_number_quality_update",
            f"Límite bajó de {old_limit} a {current_limit}",
        )
    else:
        logger.info(
            "phone_number_quality_update sin degradación detectada: %s -> %s",
            old_limit,
            current_limit,
        )


def _is_tier_degradation(old_limit: str | None, current_limit: str | None) -> bool:
    if old_limit not in _QUALITY_TIER_ORDER or current_limit not in _QUALITY_TIER_ORDER:
        return False
    return _QUALITY_TIER_ORDER.index(current_limit) < _QUALITY_TIER_ORDER.index(old_limit)
