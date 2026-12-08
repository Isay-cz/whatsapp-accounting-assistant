"""Del archivo en memoria al borrador de la bandeja de Finanzas (orden M2).

En cuanto un comprobante se baja y pasa sus revisiones (`MediaReceiver`), se sube
al sistema de tickets: así el archivo no se queda en memoria mientras se espera al
trabajador. Después se crea el borrador. **Hasta M3** (la conversación que pregunta
cliente y tipo) el borrador se crea en seguida, sin cliente y con tipo
`desconocido`, que es lo mismo que el plan pide cuando nadie contesta: es un
borrador y lo revisa Finanzas.

**La lectura del modelo (M4)** corre a la par de la subida y viaja en el borrador
como sugerencia; sin ella (apagada, XML, falla o rechazo) el borrador se crea
igual, con `extraction` vacía.

Cada paso deja su estatus en `media_intakes` (`uploaded`, `submitted`). Un fallo
se registra con el texto del otro lado y se le avisa al trabajador; **no se
reintenta solo** (mismo criterio que la decisión #21). Reintentar a mano es
seguro: el borrador es único por `wamid` del otro lado.
"""

import asyncio
import logging
import mimetypes
from typing import Awaitable, Callable

from models.orm import Worker
from services.llm.vision import ReceiptExtractor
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


def batch_submitted_text(labels: list[str], duplicates: int, failed: int) -> str:
    """La confirmación de una tanda (M3): un solo mensaje por todos sus archivos."""
    parts: list[str] = []
    if len(labels) == 1:
        parts.append(f"Enviado a Finanzas para verificación ({labels[0]}).")
    elif labels:
        parts.append(f"Enviados a Finanzas para verificación ({', '.join(labels)}).")
    if duplicates == 1 and len(labels) == 1:
        parts.append("Parece repetido: ese archivo ya había llegado.")
    elif duplicates:
        parts.append(f"{duplicates} parece{'n' if duplicates > 1 else ''} repetido{'s' if duplicates > 1 else ''}: ya había{'n' if duplicates > 1 else ''} llegado.")
    if failed:
        noun = "comprobante" if failed == 1 else "comprobantes"
        parts.append(
            f"No pude enviar {failed} {noun} a Finanzas; mándalo{'s' if failed > 1 else ''} "
            "otra vez o avisa a un administrador."
        )
    return " ".join(parts)


def filename_for(received: ReceivedMedia) -> str:
    """El nombre del documento tal como llegó; una foto no trae: se arma uno."""
    if received.message.filename:
        return received.message.filename
    ext = EXTENSIONS.get(received.mime_type) or mimetypes.guess_extension(received.mime_type) or ""
    return f"whatsapp-{received.sha256[:10]}{ext}"


class IntakeSubmitter:
    """Sube el archivo y crea los borradores. No conoce SQLAlchemy: el trabajador y
    la bitácora entran por `worker_lookup` y `update_log`.

    Dos pasos, para que la conversación (M3) quede en medio: `upload` en cuanto el
    archivo se baja y `create_drafts` con lo que contestó el trabajador. `submit`
    hace los dos sin preguntar (sin cliente, `desconocido`).
    """

    def __init__(
        self,
        ticket_system: TicketSystemClient,
        meta: MetaClient,
        worker_lookup: WorkerLookup,
        update_log: LogUpdater,
        extractor: ReceiptExtractor | None = None,
    ):
        self._ticket_system = ticket_system
        self._meta = meta
        self._worker_lookup = worker_lookup
        self._update_log = update_log
        self._extractor = extractor

    async def upload(self, phone: str, received: ReceivedMedia) -> dict | None:
        """Sube el archivo. Regresa lo que la tanda guarda para crear el borrador
        después (nunca el contenido), o `None` si no se pudo: ya se avisó."""
        worker = await self._worker_lookup(phone)
        if worker is None or not worker.external_user_id:
            # Como en tickets (decisión #14): sin la persona del otro lado no hay a
            # nombre de quién crear el borrador, y reintentar no lo arregla.
            await self._log(received.intake_log_id, received.message.wamid,
                            status="failed", error="trabajador sin external_user_id")
            await self._meta.send_text(phone, NO_EXTERNAL_USER_TEXT)
            return None
        # Subir y leer a la vez: la lectura tarda segundos y nunca lanza.
        stored, extraction = await asyncio.gather(
            self._ticket_system.upload_intake_file(received.content),
            self._read(received),
            return_exceptions=True,
        )
        if isinstance(extraction, BaseException):
            extraction = None
        if isinstance(stored, IntakeError):
            logger.warning("No se pudo subir el comprobante %s: %s", received.message.wamid, stored)
            await self._log(received.intake_log_id, received.message.wamid,
                            status="failed", error=stored.detail)
            await self._meta.send_text(phone, SUBMIT_FAILED_TEXT)
            return None
        if isinstance(stored, BaseException):
            raise stored
        await self._log(received.intake_log_id, received.message.wamid,
                        status="uploaded", extraction=extraction)
        return {
            "log_id": str(received.intake_log_id) if received.intake_log_id else None,
            "wamid": received.message.wamid,
            "sha256": stored.sha256,
            "filename": filename_for(received),
            "caption": received.message.caption,
            "extraction": extraction,
            "external_user_id": str(worker.external_user_id),
        }

    async def create_drafts(
        self,
        phone: str,
        items: list[dict],
        *,
        client_id: str | None = None,
        kind_hint: str = "desconocido",
    ) -> None:
        """Un borrador por archivo, con la misma respuesta para toda la tanda, y una
        sola confirmación. Un fallo se registra y se cuenta en el mensaje; no se
        reintenta solo (decisión #21)."""
        labels: list[str] = []
        duplicates = 0
        failed = 0
        for item in items:
            try:
                created = await self._ticket_system.create_intake(
                    external_ref=item["wamid"],
                    submitted_by=item["external_user_id"],
                    sha256=item["sha256"],
                    filename=item["filename"],
                    kind_hint=kind_hint,
                    client_id=client_id,
                    caption=item.get("caption"),
                    extraction=item.get("extraction"),
                )
            except IntakeError as exc:
                logger.warning("No se pudo crear el borrador de %s: %s", item["wamid"], exc)
                failed += 1
                await self._log(item.get("log_id"), item["wamid"], status="failed", error=exc.detail)
                continue
            labels.append(f"C-{created.intake_number}")
            duplicates += int(created.possible_duplicate)
            await self._log(
                item.get("log_id"),
                item["wamid"],
                status="submitted",
                client_id=client_id,
                kind_hint=kind_hint,
                extraction=item.get("extraction"),
                external_intake_id=created.id,
                intake_number=created.intake_number,
            )
        if not labels and failed:
            await self._meta.send_text(phone, SUBMIT_FAILED_TEXT)
        else:
            await self._meta.send_text(phone, batch_submitted_text(labels, duplicates, failed))

    async def submit(self, phone: str, received: ReceivedMedia) -> None:
        """Subir y crear sin preguntar: sin cliente y como `desconocido` (M2)."""
        item = await self.upload(phone, received)
        if item is not None:
            await self.create_drafts(phone, [item])

    async def _read(self, received: ReceivedMedia) -> dict | None:
        """La lectura del modelo, o `None`. El extractor nunca lanza; esto es por si
        acaso: una lectura jamás tumba el envío."""
        if self._extractor is None:
            return None
        try:
            return await self._extractor.extract(received.content, received.mime_type)
        except Exception:
            logger.exception("El extractor de comprobantes lanzó para %s", received.message.wamid)
            return None

    async def _log(self, log_id, wamid: str, **values) -> None:
        """La bitácora nunca tumba el flujo (decisión #20)."""
        if log_id is None:
            return
        try:
            await self._update_log(log_id, **values)
        except Exception:
            logger.exception("No se pudo actualizar media_intakes de %s", wamid)
