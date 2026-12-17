"""Leer un comprobante con un modelo de visión (orden M4).

Mismo patrón que la extracción de títulos (`base.py`, `factory.py`): un
protocolo, un proveedor real y uno nulo, y **`extract` nunca lanza**. Sin
lectura el borrador se crea igual; Finanzas captura a mano (decisión #24).

- `VISION_PROVIDER=none` (el default) usa `NullReceiptExtractor`: no sale nada a
  la red. Prender el proveedor real pide la llave de Anthropic y el aviso de
  privacidad (plan de cgho-ops, §2.7).
- Un intento por archivo, sin reintentos en bucle: el SDK reintenta una vez lo
  que vale la pena (red, 429, 5xx) y todo queda bajo `VISION_TIMEOUT_SECONDS`.
- Los XML (CFDI) no se mandan: el sistema de tickets ya los lee sin modelo.
"""

import asyncio
import base64
import logging
from typing import Any, Protocol

from anthropic import AsyncAnthropic

from config import Settings

from .receipt import ReceiptReading, build_extraction

logger = logging.getLogger(__name__)

IMAGE_TYPES = frozenset({"image/jpeg", "image/png"})
PDF_TYPE = "application/pdf"
# El tope de la API para una imagen. Las fotos de WhatsApp llegan comprimidas;
# una más grande (un PNG mandado como documento) se queda sin lectura.
IMAGE_MAX_BYTES = 5 * 1024 * 1024
# Con pensamiento adaptativo (siempre prendido en Haiku 5.5) hace falta espacio
# para pensar además del JSON, que es corto.
MAX_TOKENS = 4096

SYSTEM_PROMPT = (
    "Lees comprobantes de pago (transferencias, depósitos, tickets de compra, "
    "facturas) que el personal de un despacho contable de la Ciudad de México "
    "manda por WhatsApp. Lo que leas es una sugerencia que una persona de "
    "Finanzas revisa antes de capturar.\n"
    "\n"
    "- Copia lo que está escrito; no lo completes ni lo deduzcas.\n"
    "- Si un dato no se lee con claridad o no aparece, déjalo en null. Es "
    "preferible null a un valor aproximado.\n"
    "- El monto es el total de la operación, no un saldo, una comisión ni un "
    "subtotal.\n"
    "- No deduzcas a qué cliente del despacho corresponde: eso lo decide una "
    "persona.\n"
    "- Si el archivo no es un comprobante o no se puede leer, usa "
    "document_type 'ilegible' y deja lo demás en null."
)
USER_TEXT = "Lee este comprobante."


class ReceiptExtractor(Protocol):
    async def extract(self, content: bytes, media_type: str) -> dict[str, Any] | None:
        """La `extraction` del contrato, o `None` si no hay lectura. Nunca lanza."""
        ...


class NullReceiptExtractor:
    """`VISION_PROVIDER=none`: nunca hay lectura."""

    async def extract(self, content: bytes, media_type: str) -> dict[str, Any] | None:
        return None


def content_block(content: bytes, media_type: str) -> dict[str, Any] | None:
    """El archivo como bloque del mensaje, o `None` si no se manda al modelo."""
    data = base64.standard_b64encode(content).decode("ascii")
    if media_type in IMAGE_TYPES:
        if len(content) > IMAGE_MAX_BYTES:
            return None
        return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": data}}
    if media_type == PDF_TYPE:
        return {
            "type": "document",
            "source": {"type": "base64", "media_type": PDF_TYPE, "data": data},
        }
    return None  # XML y cualquier otra cosa


class AnthropicReceiptExtractor:
    """Claude (Haiku por default) con salida estructurada (`messages.parse`)."""

    provider = "anthropic"

    def __init__(
        self,
        api_key: str,
        model: str,
        timeout_seconds: float,
        client: AsyncAnthropic | None = None,
    ):
        self._model = model
        self._timeout_seconds = timeout_seconds
        self._client = client or AsyncAnthropic(
            api_key=api_key, timeout=timeout_seconds, max_retries=1
        )

    async def extract(self, content: bytes, media_type: str) -> dict[str, Any] | None:
        block = content_block(content, media_type)
        if block is None:
            if media_type in IMAGE_TYPES:
                logger.info("Imagen de %d bytes: no se manda al modelo", len(content))
            return None
        try:
            reading = await asyncio.wait_for(self._read(block), timeout=self._timeout_seconds)
        except Exception as exc:  # cualquier falla deja el borrador sin lectura
            logger.warning("No se pudo leer el comprobante (%s): %s", type(exc).__name__, exc)
            return None
        if reading is None:
            return None
        try:
            return build_extraction(reading, provider=self.provider, model=self._model)
        except Exception:
            logger.exception("La lectura del comprobante no se pudo revisar")
            return None

    async def _read(self, block: dict[str, Any]) -> ReceiptReading | None:
        response = await self._client.messages.parse(
            model=self._model,
            max_tokens=MAX_TOKENS,
            system=SYSTEM_PROMPT,
            messages=[
                {"role": "user", "content": [block, {"type": "text", "text": USER_TEXT}]}
            ],
            output_config={"effort": "low"},
            output_format=ReceiptReading,
        )
        if response.stop_reason == "refusal":
            category = response.stop_details.category if response.stop_details else None
            logger.warning("El modelo no quiso leer el comprobante (categoría %s)", category)
            return None
        if response.stop_reason == "max_tokens":
            logger.warning("La lectura del comprobante se cortó por max_tokens")
            return None
        return response.parsed_output


def get_receipt_extractor(settings: Settings) -> ReceiptExtractor:
    if settings.vision_provider == "none":
        return NullReceiptExtractor()
    if settings.vision_provider == "anthropic":
        return AnthropicReceiptExtractor(
            api_key=settings.anthropic_api_key,
            model=settings.vision_model,
            timeout_seconds=settings.vision_timeout_seconds,
        )
    raise ValueError(f"Proveedor de visión desconocido: {settings.vision_provider!r}")
