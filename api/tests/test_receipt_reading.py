"""
Orden M4: leer el comprobante con Claude y revisar lo leído.

La API de Anthropic se simula con un transporte de `httpx2` (el SDK 1.x+ no usa
`httpx`, así que `pytest-httpx` no lo intercepta): se prueba la forma exacta de la
petición y qué pasa con cada respuesta. La prueba `live` sale a la red de verdad
con un comprobante inventado.
"""

import json
import os
from datetime import date

import httpx2
import pytest
from anthropic import AsyncAnthropic, DefaultAsyncHttpxClient

from services.llm.receipt import ReceiptReading, build_extraction
from services.llm.vision import (
    IMAGE_MAX_BYTES,
    AnthropicReceiptExtractor,
    NullReceiptExtractor,
    get_receipt_extractor,
)
from tests.fixtures.sample_receipt import EXPECTED, sample_receipt_pdf

MODEL = "claude-haiku-5-5"
JPEG = b"\xff\xd8\xff\xe0" + b"comprobante de prueba"
TODAY = date(2026, 12, 8)
READING = {
    "document_type": "transferencia",
    "amount": "1234.50",
    "date": "2026-12-01",
    "concept": "Pago   de honorarios",
    "reference": "EJEMPLO123",
    "counterparty_name": "Empresa Ficticia",
    "counterparty_rfc": "efi010101aaa",
    "counterparty_bank": "Banco de Ejemplo",
    "account_last4": "4321",
    "direction_hint": "entrada",
    "amount_confidence": "alta",
    "date_confidence": "media",
}


def _reading(**changes) -> ReceiptReading:
    return ReceiptReading(**{**READING, **changes})


# -- Revisar lo leído -------------------------------------------------------------------


def test_una_lectura_buena_tiene_la_forma_del_contrato():
    extraction = build_extraction(_reading(), provider="anthropic", model=MODEL, today=TODAY)

    assert extraction == {
        "schema_version": 1,
        "document_type": "transferencia",
        "amount": "1234.50",
        "date": "2026-12-01",
        "concept": "Pago de honorarios",
        "reference": "EJEMPLO123",
        "counterparty": {
            "name": "Empresa Ficticia",
            "rfc": "EFI010101AAA",
            "bank": "Banco de Ejemplo",
            "account_last4": "4321",
        },
        "direction_hint": "entrada",
        "confidence": {"amount": "alta", "date": "media"},
        "warnings": [],
        "extractor": {"provider": "anthropic", "model": MODEL, "method": "vision"},
    }


@pytest.mark.parametrize("amount", ["1,234.50", "$1234.50", "1234.5", "0.00", "-5.00", "mil"])
def test_un_monto_invalido_queda_vacio_con_aviso(amount):
    extraction = build_extraction(_reading(amount=amount), provider="anthropic", model=MODEL, today=TODAY)

    assert extraction["amount"] is None
    assert any("monto" in w for w in extraction["warnings"])
    assert extraction["date"] == "2026-12-01"  # lo demás se queda


@pytest.mark.parametrize(
    ("raw", "fragment"), [("01/12/2026", "no es válida"), ("2026-12-09", "futura")]
)
def test_una_fecha_invalida_o_futura_queda_vacia_con_aviso(raw, fragment):
    extraction = build_extraction(_reading(date=raw), provider="anthropic", model=MODEL, today=TODAY)

    assert extraction["date"] is None
    assert any(fragment in w for w in extraction["warnings"])


def test_textos_largos_se_recortan_y_la_cuenta_invalida_se_vacia():
    extraction = build_extraction(
        _reading(concept="x" * 400, reference="r" * 150, account_last4="43-1"),
        provider="anthropic",
        model=MODEL,
        today=TODAY,
    )

    assert len(extraction["concept"]) == 255
    assert len(extraction["reference"]) == 100
    assert extraction["counterparty"]["account_last4"] is None
    assert extraction["warnings"]


def test_un_documento_ilegible_lo_dice():
    empty = {k: None for k in READING} | {"document_type": "ilegible"}
    extraction = build_extraction(ReceiptReading(**empty), provider="anthropic", model=MODEL, today=TODAY)

    assert extraction["document_type"] == "ilegible"
    assert extraction["counterparty"] is None
    assert extraction["warnings"] == ["El modelo no pudo leer el comprobante"]


# -- La petición a Anthropic ------------------------------------------------------------


def _message(text: str | None = None, *, stop_reason="end_turn", stop_details=None) -> dict:
    content = [{"type": "text", "text": text}] if text is not None else []
    return {
        "id": "msg_prueba",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "stop_details": stop_details,
        "usage": {"input_tokens": 10, "output_tokens": 10},
    }


class FakeAnthropic:
    """Contesta con lo que se le dé y guarda cada petición."""

    def __init__(self, *responses: httpx2.Response | Exception):
        self.responses = list(responses)
        self.requests: list[dict] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def extractor(self, timeout_seconds: float = 5) -> AnthropicReceiptExtractor:
        client = AsyncAnthropic(
            api_key="sk-ant-de-prueba",
            max_retries=0,
            http_client=DefaultAsyncHttpxClient(transport=httpx2.MockTransport(self.handler)),
        )
        return AnthropicReceiptExtractor(
            api_key="sk-ant-de-prueba", model=MODEL, timeout_seconds=timeout_seconds, client=client
        )


async def test_una_foto_va_como_imagen_con_salida_estructurada():
    api = FakeAnthropic(httpx2.Response(200, json=_message(json.dumps(READING))))

    extraction = await api.extractor().extract(JPEG, "image/jpeg")

    assert extraction["amount"] == "1234.50"
    assert extraction["extractor"] == {"provider": "anthropic", "model": MODEL, "method": "vision"}
    body = api.requests[0]
    assert body["model"] == MODEL
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert "document_type" in body["output_config"]["format"]["schema"]["properties"]
    first, second = body["messages"][0]["content"]
    assert first["type"] == "image"  # el archivo antes del texto
    assert first["source"]["media_type"] == "image/jpeg"
    assert second["type"] == "text"
    assert "cliente" in body["system"]  # no deduce el cliente


async def test_un_pdf_va_como_documento():
    api = FakeAnthropic(httpx2.Response(200, json=_message(json.dumps(READING))))

    await api.extractor().extract(sample_receipt_pdf(), "application/pdf")

    block = api.requests[0]["messages"][0]["content"][0]
    assert block["type"] == "document"
    assert block["source"]["media_type"] == "application/pdf"


@pytest.mark.parametrize("mime_type", ["application/xml", "text/xml"])
async def test_un_xml_no_se_manda_al_modelo(mime_type):
    api = FakeAnthropic()

    assert await api.extractor().extract(b"<cfdi/>", mime_type) is None
    assert api.requests == []


async def test_una_imagen_que_pasa_del_tope_de_la_api_no_se_manda():
    api = FakeAnthropic()

    assert await api.extractor().extract(b"\x89PNG" + b"0" * IMAGE_MAX_BYTES, "image/png") is None
    assert api.requests == []


async def test_un_monto_invalido_del_modelo_queda_vacio_con_aviso():
    api = FakeAnthropic(
        httpx2.Response(200, json=_message(json.dumps({**READING, "amount": "1,234.50"})))
    )

    extraction = await api.extractor().extract(JPEG, "image/jpeg")

    assert extraction["amount"] is None
    assert extraction["warnings"]


async def test_si_el_modelo_se_niega_no_hay_lectura():
    api = FakeAnthropic(
        httpx2.Response(
            200,
            json=_message(
                stop_reason="refusal",
                stop_details={"type": "refusal", "category": None, "explanation": None},
            ),
        )
    )

    assert await api.extractor().extract(JPEG, "image/jpeg") is None


async def test_si_se_corta_por_max_tokens_no_hay_lectura():
    api = FakeAnthropic(httpx2.Response(200, json=_message('{"document_type": "trans', stop_reason="max_tokens")))

    assert await api.extractor().extract(JPEG, "image/jpeg") is None


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(500, json={"type": "error", "error": {"type": "api_error", "message": "x"}}),
        httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "x"}}),
        httpx2.Response(200, json=_message("esto no es json")),
        httpx2.Response(200, json=_message(json.dumps({**READING, "document_type": "pagare"}))),
        httpx2.ConnectError("sin red"),
    ],
    ids=["500", "401", "no-json", "fuera-del-esquema", "sin-red"],
)
async def test_cualquier_falla_deja_el_comprobante_sin_lectura(response):
    api = FakeAnthropic(response)

    assert await api.extractor().extract(JPEG, "image/jpeg") is None
    assert len(api.requests) == 1  # un intento, sin reintentos en bucle


async def test_si_tarda_de_mas_no_hay_lectura():
    import asyncio

    class Slow:
        class messages:
            @staticmethod
            async def parse(**kwargs):
                await asyncio.sleep(5)

    extractor = AnthropicReceiptExtractor(api_key="k", model=MODEL, timeout_seconds=0.05, client=Slow())

    assert await extractor.extract(JPEG, "image/jpeg") is None


# -- Prendida o apagada -------------------------------------------------------------------


async def test_apagada_no_hay_lectura():
    assert await NullReceiptExtractor().extract(JPEG, "image/jpeg") is None


def test_el_proveedor_lo_decide_la_configuracion():
    class Settings:
        vision_provider = "none"
        anthropic_api_key = ""
        vision_model = MODEL
        vision_timeout_seconds = 30.0

    assert isinstance(get_receipt_extractor(Settings()), NullReceiptExtractor)
    Settings.vision_provider = "anthropic"
    Settings.anthropic_api_key = "sk-ant-de-prueba"
    assert isinstance(get_receipt_extractor(Settings()), AnthropicReceiptExtractor)


# -- Contra la API real ---------------------------------------------------------------------


@pytest.mark.live
@pytest.mark.skipif(not os.environ.get("ANTHROPIC_API_KEY"), reason="sin ANTHROPIC_API_KEY")
async def test_live_lee_el_comprobante_de_ejemplo():
    """Sale a Anthropic con un comprobante inventado (nunca uno real)."""
    extractor = AnthropicReceiptExtractor(
        api_key=os.environ["ANTHROPIC_API_KEY"],
        model=os.environ.get("VISION_MODEL", MODEL),
        timeout_seconds=60,
    )

    extraction = await extractor.extract(sample_receipt_pdf(), "application/pdf")

    print(json.dumps(extraction, ensure_ascii=False, indent=2))
    assert extraction is not None
    assert extraction["amount"] == EXPECTED["amount"]
    assert extraction["date"] == EXPECTED["date"]
    assert extraction["counterparty"]["account_last4"] == EXPECTED["account_last4"]
