import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from config import get_settings
from database import engine
from routes.webhook import router as webhook_router
from services.alerts import get_alert_notifier
from services.buffer import get_redis, message_buffer, session
from services.conversation import (
    ConversationFlow,
    lookup_active_worker_by_phone,
    record_ticket_creation,
)
from services.inbox import reprocess_pending
from services.media import batch as media_batch
from services.media import (
    IntakeSubmitter,
    MediaReceiver,
    media_already_handled,
    record_media_intake,
    update_media_intake,
)
from services.llm import get_extractor, get_receipt_extractor
from services.meta import get_meta_client
from services.ticket_system import get_ticket_system_client, worker_sync_loop

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    redis = get_redis(settings)
    ticket_system = get_ticket_system_client(settings)
    meta_client = get_meta_client(settings)
    # Comprobantes por WhatsApp (decisión #24): se reciben (M1), se suben en seguida
    # (M2) y se leen con el modelo si VISION_PROVIDER lo prende (M4); la
    # conversación pregunta cliente y tipo por tanda (M3).
    intake_submitter = IntakeSubmitter(
        ticket_system=ticket_system,
        meta=meta_client,
        worker_lookup=lookup_active_worker_by_phone,
        update_log=update_media_intake,
        extractor=get_receipt_extractor(settings),
    )
    conversation_flow = ConversationFlow(
        redis=redis,
        settings=settings,
        llm=get_extractor(settings),
        meta=meta_client,
        ticket_system=ticket_system,
        worker_lookup=lookup_active_worker_by_phone,
        record_creation=record_ticket_creation,
        intakes=intake_submitter,
    )
    media_receiver = MediaReceiver(
        redis=redis,
        settings=settings,
        meta=meta_client,
        already_handled=media_already_handled,
        record=record_media_intake,
        on_received=conversation_flow.on_media_received,
    )
    app.state.redis = redis
    app.state.conversation_flow = conversation_flow
    app.state.media_receiver = media_receiver
    app.state.alert_notifier = get_alert_notifier(settings)

    # Re-levanta watchers de buffers/sesiones que quedaron a medias por un
    # restart durante una ventana de debounce (ver CLAUDE.md, services/buffer).
    recovered_buffers = await message_buffer.recover_watchers(
        redis,
        settings.buffer_ttl_seconds,
        conversation_flow.on_buffer_close,
        conversation_flow.session_in_progress,
    )
    recovered_sessions = await session.recover_watchers(
        redis, conversation_flow.step_timeout_handlers
    )
    recovered_batches = await media_batch.recover_watchers(
        redis,
        settings.media_batch_seconds,
        conversation_flow.on_media_batch_close,
        conversation_flow.session_in_progress,
    )
    # Pistas de cliente sin tanda (orden M6): el proceso cayó antes de soltarlas.
    released_hints = await conversation_flow.release_orphan_hints()
    logger.info(
        "Watchers recuperados al iniciar: %s buffers, %s sesiones, %s tandas; "
        "%s pistas de cliente sin tanda devueltas al buffer",
        recovered_buffers,
        recovered_sessions,
        recovered_batches,
        released_hints,
    )

    # Mensajes que se guardaron y no alcanzaron a procesarse porque el proceso
    # cayó (orden B7). Va después de los vigilantes: un mensaje que ya había
    # entrado al buffer se repite ahí, y el bloque lo quita al cerrar. Nunca
    # detiene el arranque: con la base caída, /health ya lo dirá.
    try:
        reprocessed = await reprocess_pending(conversation_flow, media_receiver)
        logger.info("Mensajes sin procesar recuperados al iniciar: %s", reprocessed)
    except Exception:
        logger.exception("No se pudieron revisar los mensajes sin procesar al iniciar")

    # Poll de la whitelist contra el sistema de tickets (CLAUDE.md, decisión
    # #15). Es la única forma en que `workers` se mantiene al día: el sistema
    # de tickets nunca le pega a este bot.
    sync_task = asyncio.create_task(
        worker_sync_loop(ticket_system, settings.worker_sync_interval_seconds)
    )

    yield

    sync_task.cancel()
    try:
        await sync_task
    except asyncio.CancelledError:
        pass

    await redis.aclose()


app = FastAPI(
    title="WhatsApp Bot — CGHO Contadores",
    debug=settings.debug,
    lifespan=lifespan,
)

app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

app.include_router(webhook_router)


# Tope de la comprobación completa. Menor que el `timeout` del healthcheck del
# compose (5 s) y que el del latido de cgho-ops (10 s): un Postgres colgado
# tiene que verse como «caído», no dejar la sonda esperando.
HEALTH_TIMEOUT_SECONDS = 3.0


async def _check_dependencies(request: Request) -> None:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    await request.app.state.redis.ping()


@app.get("/health")
async def health(request: Request):
    """Sano = puede atender: Postgres y Redis contestan.

    Es lo que vigilan el healthcheck del compose y el latido del sistema de
    tickets (`BOT_HEARTBEAT_HEALTHCHECK_URL` allá). Queda pública detrás del
    proxy (`/bot/health`), así que el detalle de la falla va al log y nunca a
    la respuesta."""
    try:
        await asyncio.wait_for(_check_dependencies(request), HEALTH_TIMEOUT_SECONDS)
    except Exception:
        logger.exception("Health check falló")
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}
