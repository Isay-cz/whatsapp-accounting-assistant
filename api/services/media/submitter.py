"""Del archivo en memoria al borrador de la bandeja de Finanzas (orden M2).

En cuanto un comprobante se baja y pasa sus revisiones (`MediaReceiver`), se sube
al sistema de tickets: así el archivo no se queda en memoria mientras se espera al
trabajador. Después se crea el borrador. **Hasta M3** (la conversación que pregunta
cliente y tipo) el borrador se crea en seguida, sin cliente y con tipo
`desconocido`, que es lo mismo que el plan pide cuando nadie contesta: es un
borrador y lo revisa Finanzas.

Cada paso deja su estatus en `media_intakes` (`uploaded`, `submitted`). Un fallo
se registra con el texto del otro lado y se le avisa al trabajador; **no se
reintenta solo** (mismo criterio que la decisión #21). Reintentar a mano es
seguro: el borrador es único por `wamid` del otro lado.
"""

import logging
import mimetypes
from typing import Awaitable, Callable

from models.orm import Worker
from services.meta.client import MetaClient
from services.ticket_system.client import IntakeError, TicketSystemClient

from .receiver import ReceivedMedia

logger = logging.getLogger(__name__)

SUBMIT_FAILED_TEXT = (
    "No pude enviar tu comprobante a Finanzas. Mándalo otra vez; si sigue fallando, "
    "avisa a un administrador."
)
NO_EXTERNAL_USER_TEXT = (
    "No pude enviar tu comprobante: tu usuario no está vinculado al sistema todavía. "
    "Avisa a un administrador."
)

# La extensión que se le pone al nombre de una foto (WhatsApp no manda nombre).
EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "application/pdf": ".pdf",
    "application/xml": ".xml",
    "text/xml": ".xml",
}

WorkerLookup = Callable[[str], Awaitable[Worker | None]]
LogUpdater = Callable[..., Awaitable[None]]


def submitted_text(label: str, possible_duplicate: bool) -> str:
    text = f"Enviado a Finanzas para verificación ({label})."
    if possible_duplicate:
        text += " Parece repetido: ese archivo ya había llegado."
    return text


def filename_for(received: ReceivedMedia) -> str:
    """El nombre del documento tal como llegó; una foto no trae: se arma uno."""
    if received.message.filename:
        return received.message.filename
    ext = EXTENSIONS.get(received.mime_type) or mimetypes.guess_extension(received.mime_type) or ""
    return f"whatsapp-{received.sha256[:10]}{ext}"


class IntakeSubmitter:
    """Sube el archivo y crea el borrador. No conoce SQLAlchemy: el trabajador y la
    bitácora entran por `worker_lookup` y `update_log`."""

    def __init__(
        self,
        ticket_system: TicketSystemClient,
        meta: MetaClient,
        worker_lookup: WorkerLookup,
        update_log: LogUpdater,
    ):
        self._ticket_system = ticket_system
        self._meta = meta
        self._worker_lookup = worker_lookup
        self._update_log = update_log

    async def submit(self, phone: str, received: ReceivedMedia) -> None:
        worker = await self._worker_lookup(phone)
        if worker is None or not worker.external_user_id:
            # Como en tickets (decisión #14): sin la persona del otro lado no hay a
            # nombre de quién crear el borrador, y reintentar no lo arregla.
            await self._log(received, status="failed", error="trabajador sin external_user_id")
            await self._meta.send_text(phone, NO_EXTERNAL_USER_TEXT)
            return

        try:
            stored = await self._ticket_system.upload_intake_file(received.content)
        except IntakeError as exc:
            return await self._fail(phone, received, exc)
        await self._log(received, status="uploaded")

        try:
            created = await self._ticket_system.create_intake(
                external_ref=received.message.wamid,
                submitted_by=str(worker.external_user_id),
                sha256=stored.sha256,
                filename=filename_for(received),
                kind_hint="desconocido",
                client_id=None,
                caption=received.message.caption,
                extraction=None,
            )
        except IntakeError as exc:
            return await self._fail(phone, received, exc)

        await self._log(
            received,
            status="submitted",
            kind_hint="desconocido",
            external_intake_id=created.id,
            intake_number=created.intake_number,
        )
        await self._meta.send_text(
            phone, submitted_text(f"C-{created.intake_number}", created.possible_duplicate)
        )

    async def _fail(self, phone: str, received: ReceivedMedia, exc: IntakeError) -> None:
        logger.warning("No se pudo enviar el comprobante %s: %s", received.message.wamid, exc)
        await self._log(received, status="failed", error=exc.detail)
        await self._meta.send_text(phone, SUBMIT_FAILED_TEXT)

    async def _log(self, received: ReceivedMedia, **values) -> None:
        """La bitácora nunca tumba el flujo (decisión #20)."""
        if received.intake_log_id is None:
            return
        try:
            await self._update_log(received.intake_log_id, **values)
        except Exception:
            logger.exception("No se pudo actualizar media_intakes de %s", received.message.wamid)
