"""Lo que el modelo leyó de un comprobante, ya revisado (orden M4).

El modelo regresa un `ReceiptReading` (la forma que se le pide con salida
estructurada) y aquí se convierte en la `extraction` que espera el sistema de
tickets (`docs/INTEGRACION-BOT-WHATSAPP.md` de cgho-ops, `schema_version` 1).

**Nunca lanza ni descarta el comprobante:** lo que no cumple queda en `None` con
un aviso en `warnings`, igual que lo vuelve a revisar el otro lado. Es una
sugerencia para Finanzas, no un dato: perder el comprobante por una mala lectura
sería peor que capturarlo a mano.
"""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1
# Las fechas de negocio son de la CDMX (decisión #39 de cgho-ops): "no futura" se
# mide contra el día de allá, no contra UTC.
BUSINESS_TZ = ZoneInfo("America/Mexico_City")

AMOUNT_RE = re.compile(r"\d{1,10}\.\d{2}")
LAST4_RE = re.compile(r"\d{4}")
TEXT_LIMITS = {"concept": 255, "reference": 100}
COUNTERPARTY_LIMITS = {"name": 255, "rfc": 13, "bank": 100}

DocumentType = Literal["transferencia", "deposito", "ticket_compra", "factura", "otro", "ilegible"]
Direction = Literal["entrada", "salida"]
Confidence = Literal["alta", "media", "baja"]


# La forma que se le pide al modelo. Plana y con todo obligatorio (pero anulable):
# así la salida estructurada no puede omitir un campo. El docstring y las
# descripciones viajan en el esquema: son para el modelo.
class ReceiptReading(BaseModel):
    """Lo que dice un comprobante de pago, copiado tal como está escrito."""

    document_type: DocumentType = Field(
        description="Qué es el documento. 'ilegible' si no se puede leer."
    )
    amount: str | None = Field(
        description=(
            "El total de la operación, solo dígitos y punto con dos decimales, "
            "sin símbolo ni comas (ej. 1234.50). No un saldo ni una comisión."
        )
    )
    date: str | None = Field(description="La fecha de la operación, AAAA-MM-DD.")
    concept: str | None = Field(description="El concepto o la descripción, tal como está escrito.")
    reference: str | None = Field(
        description="La referencia, el folio, la clave de rastreo o el número de autorización."
    )
    counterparty_name: str | None = Field(
        description="El nombre de la otra parte (quien recibe o quien manda), tal como está escrito."
    )
    counterparty_rfc: str | None = Field(description="El RFC de la otra parte, si aparece.")
    counterparty_bank: str | None = Field(description="El banco de la otra parte, si aparece.")
    account_last4: str | None = Field(
        description="Los últimos 4 dígitos de la cuenta o tarjeta de la otra parte."
    )
    direction_hint: Direction | None = Field(
        description="'entrada' si el dinero llega al despacho, 'salida' si sale; null si no es claro."
    )
    amount_confidence: Confidence | None = Field(description="Qué tan claro se lee el monto.")
    date_confidence: Confidence | None = Field(description="Qué tan claro se lee la fecha.")


def business_today() -> date:
    return datetime.now(BUSINESS_TZ).date()


def _clean_text(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    compact = " ".join(value.split())
    return compact[:limit] or None


def build_extraction(
    reading: ReceiptReading,
    *,
    provider: str,
    model: str,
    method: str = "vision",
    today: date | None = None,
) -> dict[str, Any]:
    """`ReceiptReading` → `extraction` del contrato, con lo inválido en `None`."""
    today = today or business_today()
    warnings: list[str] = []

    amount: str | None = None
    raw_amount = (reading.amount or "").strip()
    if raw_amount:
        if AMOUNT_RE.fullmatch(raw_amount) and Decimal(raw_amount) > 0:
            amount = raw_amount
        else:
            warnings.append(f"El monto leído no es válido ({raw_amount[:30]}); se dejó vacío")

    on_date: str | None = None
    raw_date = (reading.date or "").strip()
    if raw_date:
        try:
            parsed = date.fromisoformat(raw_date)
        except ValueError:
            warnings.append(f"La fecha leída no es válida ({raw_date[:30]}); se dejó vacía")
        else:
            if parsed > today:
                warnings.append(f"La fecha leída es futura ({parsed.isoformat()}); se dejó vacía")
            else:
                on_date = parsed.isoformat()

    last4 = (reading.account_last4 or "").strip() or None
    if last4 is not None and not LAST4_RE.fullmatch(last4):
        warnings.append("Los últimos 4 dígitos de la cuenta no son válidos; se dejaron vacíos")
        last4 = None
    rfc = _clean_text(reading.counterparty_rfc, COUNTERPARTY_LIMITS["rfc"])
    counterparty = {
        "name": _clean_text(reading.counterparty_name, COUNTERPARTY_LIMITS["name"]),
        "rfc": rfc.upper() if rfc else None,
        "bank": _clean_text(reading.counterparty_bank, COUNTERPARTY_LIMITS["bank"]),
        "account_last4": last4,
    }
    if reading.document_type == "ilegible":
        warnings.append("El modelo no pudo leer el comprobante")

    return {
        "schema_version": SCHEMA_VERSION,
        "document_type": reading.document_type,
        "amount": amount,
        "date": on_date,
        "concept": _clean_text(reading.concept, TEXT_LIMITS["concept"]),
        "reference": _clean_text(reading.reference, TEXT_LIMITS["reference"]),
        "counterparty": counterparty if any(counterparty.values()) else None,
        "direction_hint": reading.direction_hint,
        "confidence": {"amount": reading.amount_confidence, "date": reading.date_confidence},
        "warnings": warnings,
        "extractor": {"provider": provider, "model": model, "method": method},
    }
