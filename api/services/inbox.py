"""Procesamiento de un mensaje ya guardado en `raw_messages`.

El webhook guarda la fila y contesta 200 (decisión #11); el trabajo sale en
segundo plano por `process_message`. Esa fila se escribe **antes** de
procesar, así que si el proceso cae en medio, el reintento de Meta se descarta
como duplicado y el mensaje se perdería. Por eso `processed_at` se llena solo
al terminar, y al arrancar `reprocess_pending` vuelve a procesar lo que se
quedó sin él (orden B7).
"""

import logging
from datetime import timedelta

from sqlalchemy import func, select, update

from database import AsyncSessionLocal
from models.orm import RawMessage
from models.schemas import InteractiveReply
from services.conversation import ConversationFlow
from services.media import MEDIA_KINDS, MediaReceiver

logger = logging.getLogger(__name__)

# Hasta dónde mira atrás el arranque. Un mensaje más viejo ya perdió su
# contexto (el buffer y la sesión de entonces vencieron): meterlo ahora
# armaría un bloque fuera de tiempo, así que se deja y se avisa en el log.
REPROCESS_WINDOW = timedelta(hours=1)


def parse_interactive_reply(message: dict) -> InteractiveReply | None:
    interactive = message.get("interactive", {}) or {}
    reply_type = interactive.get("type")
    reply_data = interactive.get(reply_type) if reply_type else None
    if not reply_type or not reply_data or not reply_data.get("id"):
        return None
    return InteractiveReply(type=reply_type, id=reply_data["id"], title=reply_data.get("title", ""))


def message_body(message: dict) -> str:
    msg_type = message.get("type")
    if msg_type == "text":
        return message.get("text", {}).get("body", "")
    if msg_type == "interactive":
        reply = parse_interactive_reply(message)
        return reply.title if reply else ""
    if msg_type in ("image", "document"):
        # El pie de foto: lo que el trabajador escribió con el comprobante (M1).
        return (message.get(msg_type) or {}).get("caption") or ""
    return ""


async def _handle(
    phone: str,
    message: dict,
    conversation_flow: ConversationFlow,
    media_receiver: MediaReceiver | None,
) -> None:
    msg_type = message.get("type")
    if msg_type == "text":
        text = message.get("text", {}).get("body", "").strip()
        if text:
            # El wamid viaja hasta el buffer para poder vincular después esta
            # fila de `raw_messages` con el ticket que genere (decisión #20).
            await conversation_flow.handle_incoming_message(
                phone, text, wamid=message.get("id")
            )
    elif msg_type == "interactive":
        reply = parse_interactive_reply(message)
        if reply:
            await conversation_flow.handle_interactive_reply(phone, reply.id)
    elif msg_type in MEDIA_KINDS and media_receiver is not None:
        # Un comprobante (orden M1): se revisa y se baja en memoria. Subirlo y
        # preguntar cliente y tipo son M2 y M3. La tanda cuenta como abierta desde
        # ahora, antes de bajarlo, para que un texto rápido sea su pista (M6).
        await conversation_flow.media_arriving(phone)
        try:
            await media_receiver.handle(phone, message)
        finally:
            await conversation_flow.media_settled(phone)
    else:
        logger.info("Tipo de mensaje sin manejar: %s", msg_type)


async def mark_processed(wamid: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(
            update(RawMessage)
            .where(RawMessage.wamid == wamid, RawMessage.processed_at.is_(None))
            .values(processed_at=func.now())
        )
        await db.commit()


async def process_message(
    phone: str,
    message: dict,
    conversation_flow: ConversationFlow,
    media_receiver: MediaReceiver | None = None,
) -> None:
    """Trabajo pesado (LLM, llamadas al sistema de tickets) fuera del ciclo
    request/response del webhook.

    Si el manejo lanza, la fila se queda sin `processed_at` y el siguiente
    arranque la reintenta. Si lo que falla es marcarla, se loguea: el mensaje
    ya se atendió, y el bloque del buffer quita un `wamid` repetido."""
    await _handle(phone, message, conversation_flow, media_receiver)
    wamid = message.get("id")
    if not wamid:
        return
    try:
        await mark_processed(wamid)
    except Exception:
        logger.exception("No se pudo marcar como procesado el mensaje %s", wamid)


async def reprocess_pending(
    conversation_flow: ConversationFlow, media_receiver: MediaReceiver | None = None
) -> int:
    """Al arrancar, después de recuperar los vigilantes: procesa en orden de
    llegada los mensajes de la última hora que se guardaron y no se
    procesaron. Nunca tumba el arranque: un error se loguea y se sigue con el
    siguiente mensaje."""
    async with AsyncSessionLocal() as db:
        pending = (
            await db.execute(
                select(RawMessage.wamid, RawMessage.payload)
                .where(
                    RawMessage.processed_at.is_(None),
                    RawMessage.received_at >= func.now() - REPROCESS_WINDOW,
                )
                .order_by(RawMessage.received_at, RawMessage.id)
            )
        ).all()
        stale = (
            await db.execute(
                select(func.count())
                .select_from(RawMessage)
                .where(
                    RawMessage.processed_at.is_(None),
                    RawMessage.received_at < func.now() - REPROCESS_WINDOW,
                )
            )
        ).scalar_one()

    if stale:
        logger.warning(
            "%s mensajes sin procesar tienen más de %s; no se reprocesan",
            stale,
            REPROCESS_WINDOW,
        )

    reprocessed = 0
    for wamid, payload in pending:
        phone = (payload or {}).get("from")
        if not phone:
            logger.warning("Mensaje %s sin remitente en su payload; no se reprocesa", wamid)
            continue
        try:
            await process_message(phone, payload, conversation_flow, media_receiver)
            reprocessed += 1
        except Exception:
            logger.exception("No se pudo reprocesar el mensaje %s", wamid)
    return reprocessed
