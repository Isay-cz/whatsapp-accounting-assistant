"""Comprobantes que llegan por WhatsApp (orden M1): del mensaje al archivo en memoria.

Un trabajador de la whitelist manda una foto, un PDF o un XML. Aquí se decide si
se acepta y se baja de Meta; subirlo al sistema de tickets y preguntar cliente y
tipo son M2 y M3. El archivo **nunca se escribe a disco** (decisión I9 del plan).

Orden de las revisiones, de la más barata a la más cara, para no pedirle nada a
Meta ni gastar el modelo con lo que se va a rechazar:

1. Ya se atendió ese mensaje (reintento de Meta, reproceso de B7): no se hace nada.
2. Límite por trabajador y por hora (`MEDIA_MAX_PER_HOUR`).
3. El tipo que dice el mensaje: JPG, PNG, PDF o XML. Un sticker (`webp`) cae aquí.
4. Los datos del archivo en Meta: el tipo otra vez y el tamaño, antes de bajar.
5. La descarga: host permitido, tope mientras llega y el SHA-256 (`MetaClient`).

Cada intento deja su fila en `media_intakes` (decisión #20): también los rechazos
y las fallas, que de otro modo no dejan rastro. Al trabajador se le dice qué se
acepta o que vuelva a intentar; nunca se le deja sin respuesta ante un rechazo.
"""

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable

from redis.asyncio import Redis

from config import Settings
from services.buffer.keys import KEY_PREFIX
from services.meta.client import MediaError, MetaClient

logger = logging.getLogger(__name__)

# Los tipos de mensaje que traen un archivo. Solo `image` y `document` pueden ser un
# comprobante; los demás pasan por aquí para contestarle al trabajador qué se acepta
# en vez de dejarlo sin respuesta (un sticker, una nota de voz, un video).
MEDIA_KINDS = ("image", "document", "sticker", "audio", "video")

# Lo que acepta también el sistema de tickets (detecta el tipo por contenido).
ACCEPTED_MIME_TYPES = frozenset(
    {"image/jpeg", "image/png", "application/pdf", "application/xml", "text/xml"}
)

RATE_LIMIT_TEXT = (
    "Ya recibí muchos comprobantes tuyos en la última hora. Espera un poco antes de "
    "mandar más."
)
DOWNLOAD_FAILED_TEXT = (
    "No pude bajar el archivo que mandaste. Mándalo otra vez; si sigue fallando, avisa "
    "a un administrador."
)


def rejected_text(max_bytes: int) -> str:
    mb = max_bytes // (1024 * 1024)
    return (
        "Solo puedo recibir comprobantes en JPG, PNG, PDF o XML (la factura), de hasta "
        f"{mb} MB."
    )


def rate_key(phone: str, now: datetime | None = None) -> str:
    hour = (now or datetime.now(timezone.utc)).strftime("%Y%m%d%H")
    return f"{KEY_PREFIX}media:rate:{phone}:{hour}"


@dataclass(frozen=True)
class MediaMessage:
    """Lo que trae un mensaje `image` o `document` de Cloud API."""

    wamid: str
    kind: str  # uno de `MEDIA_KINDS`
    media_id: str
    mime_type: str | None
    sha256: str | None
    caption: str | None
    filename: str | None


def parse_media(message: dict) -> MediaMessage | None:
    """Parseo defensivo (`.get()` siempre): hay campos reales que Meta no documenta."""
    kind = message.get("type")
    if kind not in MEDIA_KINDS:
        return None
    data = message.get(kind) or {}
    media_id = data.get("id")
    wamid = message.get("id")
    if not media_id or not wamid:
        return None
    mime = data.get("mime_type")
    # Meta manda a veces parámetros: «image/jpeg; codecs=…».
    mime = mime.split(";")[0].strip().lower() if isinstance(mime, str) else None
    return MediaMessage(
        wamid=wamid,
        kind=kind,
        media_id=str(media_id),
        mime_type=mime or None,
        sha256=data.get("sha256"),
        caption=(data.get("caption") or None) if kind in ("image", "document") else None,
        filename=(data.get("filename") or None) if kind == "document" else None,
    )


@dataclass(frozen=True)
class MediaLog:
    """Una fila de `media_intakes`, sin las referencias que resuelve quien la escribe."""

    wamid: str
    media_id: str
    status: str
    mime_type: str | None = None
    sha256: str | None = None
    size_bytes: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class ReceivedMedia:
    """Un archivo ya bajado y revisado, en memoria, listo para subirse (M2)."""

    intake_log_id: object
    message: MediaMessage
    content: bytes
    mime_type: str
    sha256: str


AlreadyHandled = Callable[[str], Awaitable[bool]]
MediaRecorder = Callable[[MediaLog], Awaitable[object | None]]
# Lo que sigue con un archivo ya bajado (M2: subirlo y crear el borrador).
OnReceived = Callable[[str, "ReceivedMedia"], Awaitable[None]]


class MediaReceiver:
    """Recibe un mensaje de imagen o documento. No conoce SQLAlchemy: la bitácora
    entra por `already_handled` y `record`, como en `ConversationFlow`."""

    def __init__(
        self,
        redis: Redis,
        settings: Settings,
        meta: MetaClient,
        already_handled: AlreadyHandled,
        record: MediaRecorder,
        on_received: OnReceived | None = None,
    ):
        self._redis = redis
        self._settings = settings
        self._meta = meta
        self._already_handled = already_handled
        self._record = record
        self._on_received = on_received

    async def handle(self, phone: str, message: dict) -> ReceivedMedia | None:
        media = parse_media(message)
        if media is None:
            logger.info("Mensaje de medio sin id: se ignora")
            return None
        if await self._already_handled(media.wamid):
            logger.info("El medio %s ya se atendió; no se vuelve a bajar", media.wamid)
            return None

        if not await self._within_rate(phone):
            await self._log(media, "rejected", error="límite por hora")
            return None

        max_bytes = self._settings.media_max_bytes
        if media.kind not in ("image", "document") or media.mime_type not in ACCEPTED_MIME_TYPES:
            await self._reject(phone, media, f"tipo no aceptado: {media.mime_type}")
            return None

        try:
            info = await self._meta.get_media_info(media.media_id)
        except MediaError as exc:
            return await self._fail(phone, media, str(exc))
        mime = (info.mime_type or media.mime_type or "").split(";")[0].strip().lower()
        if mime not in ACCEPTED_MIME_TYPES:
            await self._reject(phone, media, f"tipo no aceptado: {mime}")
            return None
        if info.file_size is not None and info.file_size > max_bytes:
            await self._reject(phone, media, f"pesa {info.file_size} bytes", mime=mime)
            return None

        try:
            content = await self._meta.download_media(
                info.url, max_bytes, expected_sha256=info.sha256 or media.sha256
            )
        except MediaError as exc:
            if exc.reason == "too_large":
                await self._reject(phone, media, str(exc), mime=mime)
                return None
            return await self._fail(phone, media, str(exc), mime=mime)

        sha = hashlib.sha256(content).hexdigest()
        log_id = await self._log(
            media, "received", mime=mime, sha256=sha, size_bytes=len(content)
        )
        received = ReceivedMedia(
            intake_log_id=log_id, message=media, content=content, mime_type=mime, sha256=sha
        )
        if self._on_received is not None:
            await self._on_received(phone, received)
        return received

    async def _within_rate(self, phone: str) -> bool:
        """Cuenta el mensaje en la hora en curso. Se avisa una vez, al pasar el límite:
        a quien sigue mandando no se le contesta cada foto."""
        key = rate_key(phone)
        count = await self._redis.incr(key)
        if count == 1:
            await self._redis.expire(key, 3600)
        limit = self._settings.media_max_per_hour
        if count <= limit:
            return True
        if count == limit + 1:
            await self._meta.send_text(phone, RATE_LIMIT_TEXT)
        logger.info("Medio de %s fuera del límite por hora (%s)", phone, count)
        return False

    async def _reject(
        self, phone: str, media: MediaMessage, error: str, mime: str | None = None
    ) -> None:
        await self._log(media, "rejected", mime=mime, error=error)
        await self._meta.send_text(phone, rejected_text(self._settings.media_max_bytes))

    async def _fail(
        self, phone: str, media: MediaMessage, error: str, mime: str | None = None
    ) -> None:
        logger.warning("No se pudo bajar el medio %s: %s", media.wamid, error)
        await self._log(media, "failed", mime=mime, error=error)
        await self._meta.send_text(phone, DOWNLOAD_FAILED_TEXT)
        return None

    async def _log(
        self,
        media: MediaMessage,
        status: str,
        *,
        mime: str | None = None,
        sha256: str | None = None,
        size_bytes: int | None = None,
        error: str | None = None,
    ) -> object | None:
        """La bitácora nunca tumba el flujo (decisión #20): un error se loguea."""
        try:
            return await self._record(
                MediaLog(
                    wamid=media.wamid,
                    media_id=media.media_id,
                    status=status,
                    mime_type=mime or media.mime_type,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    error=error,
                )
            )
        except Exception:
            logger.exception("No se pudo registrar el medio %s en media_intakes", media.wamid)
            return None
