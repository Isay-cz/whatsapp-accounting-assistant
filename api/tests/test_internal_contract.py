"""Lo que el bot manda y lee contra la foto del contrato `/internal` (orden B12).

La API es de cgho-ops, en otro repo, y su forma está copiada a mano aquí
(`models/schemas.py`, `services/ticket_system/client.py`). Las demás pruebas
simulan sus respuestas, así que un campo renombrado allá pasaría sin que nada
fallara. `contract/internal-openapi.json` es una **copia idéntica** de la foto que
el CI de cgho-ops compara con su API (su decisión #75): no se edita aquí.

Cuando el contrato cambia, la copia se trae a mano desde
`cgho-ops/backend/tests/contract/internal-openapi.json`. Si se olvida, estas
pruebas siguen en verde con la foto vieja.

Los cuerpos no se escriben a mano: se captura la petición que arma el cliente de
verdad y eso es lo que se valida.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from pydantic import BaseModel

from models.schemas import (
    ClientSearchResult,
    CreatedIntake,
    CreatedTicket,
    Priority,
    StoredIntakeFile,
    WorkerSync,
)
from services.conversation.orchestrator import KIND_OPTIONS
from services.llm.fallback import clamp_title, fallback_title
from services.llm.receipt import ReceiptReading, build_extraction
from services.ticket_system.client import TicketSystemClient

CONTRACT = json.loads(
    (Path(__file__).parent / "contract" / "internal-openapi.json").read_text(encoding="utf-8")
)
SCHEMAS = CONTRACT["components"]["schemas"]

BASE_URL = "http://ticket-system.test"
PERSON_ID = "11111111-1111-1111-1111-111111111111"
CLIENT_ID = "22222222-2222-2222-2222-222222222222"
SHA256 = "ab" * 32

SEARCH = ("get", "/internal/clients/search")
TICKETS = ("post", "/internal/tickets")
WORKERS = ("get", "/internal/workers")
FILES = ("put", "/internal/finance/intake-files")
INTAKES = ("post", "/internal/finance/intakes")

TICKET_RESPONSE = {"id": PERSON_ID, "ticket_number": 482}
INTAKE_RESPONSE = {"id": PERSON_ID, "intake_number": 31, "possible_duplicate": False}
FILE_RESPONSE = {"sha256": SHA256, "size_bytes": 3, "content_type": "image/jpeg"}


def _operation(route: tuple[str, str]) -> dict[str, Any]:
    method, path = route
    assert method in CONTRACT["paths"].get(path, {}), (
        f"El bot llama a {method.upper()} {path}, que ya no está en el contrato"
    )
    return CONTRACT["paths"][path][method]


def _resolve(schema: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in schema:
        return SCHEMAS[schema["$ref"].rsplit("/", 1)[-1]]
    return schema


def _response(route: tuple[str, str], status: str, list_field: str | None = None) -> dict[str, Any]:
    """El esquema de una respuesta; con `list_field`, el de cada fila de esa lista."""
    responses = _operation(route)["responses"]
    assert status in responses, f"{route} ya no responde {status}"
    schema = _resolve(responses[status]["content"]["application/json"]["schema"])
    if list_field is None:
        return schema
    assert list_field in schema["properties"], f"{route} ya no trae `{list_field}`"
    return _resolve(schema["properties"][list_field]["items"])


def _types(schema: dict[str, Any]) -> set[str]:
    if "anyOf" in schema:
        return set().union(*(_types(option) for option in schema["anyOf"]))
    return {_resolve(schema)["type"]}


def _body_errors(route: tuple[str, str], body: Any) -> list[str]:
    ref = _operation(route)["requestBody"]["content"]["application/json"]["schema"]
    validator = Draft202012Validator(
        {**ref, "components": CONTRACT["components"]},
        format_checker=Draft202012Validator.FORMAT_CHECKER,
    )
    errors = [f"{error.json_path}: {error.message}" for error in validator.iter_errors(body)]
    # Un esquema sin `additionalProperties: false` acepta la llave de más y la
    # ignora: el dato se perdería en silencio. Aquí también es un error.
    unknown = set(body) - set(_resolve(ref)["properties"])
    return errors + [f"$.{name}: no está en el contrato" for name in sorted(unknown)]


def _client() -> TicketSystemClient:
    return TicketSystemClient(base_url=BASE_URL, internal_api_token="token-de-prueba")


def _sent(httpx_mock, route: tuple[str, str]):
    """La petición que salió, comprobando que es la ruta y el método del contrato."""
    request = httpx_mock.get_requests()[-1]
    assert (request.method.lower(), request.url.path) == route
    assert _operation(route)["security"] == [{"HTTPBearer": []}]
    assert request.headers["Authorization"].startswith("Bearer ")
    return request


def _parameters(route: tuple[str, str], where: str) -> set[str]:
    return {p["name"] for p in _operation(route).get("parameters", []) if p["in"] == where}


# -- Lo que el bot lee ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "route", "status", "list_field"),
    [
        (ClientSearchResult, SEARCH, "200", "matches"),
        (WorkerSync, WORKERS, "200", "workers"),
        (CreatedTicket, TICKETS, "201", None),
        (CreatedTicket, TICKETS, "200", None),
        (StoredIntakeFile, FILES, "200", None),
        (CreatedIntake, INTAKES, "201", None),
        (CreatedIntake, INTAKES, "200", None),
    ],
)
def test_cada_campo_que_lee_el_bot_viene_en_la_respuesta(
    model: type[BaseModel], route, status, list_field
):
    theirs = _response(route, status, list_field)
    ours = model.model_json_schema()["properties"]

    missing = set(ours) - set(theirs["required"])
    assert not missing, f"{model.__name__} usa campos que la respuesta no garantiza: {missing}"
    for name, schema in ours.items():
        extra = _types(theirs["properties"][name]) - _types(schema)
        assert not extra, f"{model.__name__}.{name} puede llegar como {extra} y el bot no lo acepta"


# -- Lo que el bot manda ----------------------------------------------------------------


async def test_la_busqueda_de_clientes_usa_los_parametros_del_contrato(httpx_mock):
    httpx_mock.add_response(json={"matches": []})

    await _client().search_clients("bajío")

    assert set(_sent(httpx_mock, SEARCH).url.params) <= _parameters(SEARCH, "query")


async def test_el_roster_se_pide_en_la_ruta_del_contrato(httpx_mock):
    httpx_mock.add_response(json={"workers": []})

    await _client().list_workers()

    _sent(httpx_mock, WORKERS)


@pytest.mark.parametrize("client_id", [None, CLIENT_ID])
@pytest.mark.parametrize("priority", [p.value for p in Priority])
async def test_el_ticket_que_manda_el_bot_cumple_el_contrato(httpx_mock, priority, client_id):
    httpx_mock.add_response(status_code=201, json=TICKET_RESPONSE)

    await _client().create_ticket(
        title="Cliente pide CFDI",
        description="mensaje",
        priority=priority,
        created_by=PERSON_ID,
        client_id=client_id,
        idempotency_key="5b0d3a52-6a6f-4c4e-9d0e-2f1f3a4b5c6d",
    )

    request = _sent(httpx_mock, TICKETS)
    assert _body_errors(TICKETS, json.loads(request.read())) == []
    assert "Idempotency-Key" in request.headers
    assert "Idempotency-Key" in _parameters(TICKETS, "header")


@pytest.mark.parametrize("make_title", [clamp_title, fallback_title])
def test_un_titulo_largo_se_recorta_a_lo_que_acepta_el_contrato(make_title):
    limit = SCHEMAS["InternalTicketCreate"]["properties"]["title"]["maxLength"]

    assert 0 < len(make_title("palabra " * 200)) <= limit


async def test_el_archivo_se_sube_con_el_tipo_de_cuerpo_del_contrato(httpx_mock):
    httpx_mock.add_response(json=FILE_RESPONSE)

    await _client().upload_intake_file(b"\xff\xd8\xff")

    request = _sent(httpx_mock, FILES)
    assert request.headers["Content-Type"] in _operation(FILES)["requestBody"]["content"]


def _extraction(**changes) -> dict[str, Any]:
    empty = dict.fromkeys(ReceiptReading.model_fields)
    reading = ReceiptReading(**{**empty, "document_type": "transferencia", **changes})
    return build_extraction(
        reading, provider="anthropic", model="claude-haiku-5-5", today=date(2026, 12, 8)
    )


EXTRACTIONS = {
    "sin lectura": None,
    "completa": _extraction(
        amount="1234.50",
        date="2026-12-01",
        concept="Pago de honorarios",
        reference="EJEMPLO123",
        counterparty_name="Empresa Ficticia",
        counterparty_rfc="EFI010101AAA",
        counterparty_bank="Banco de Ejemplo",
        account_last4="4321",
        direction_hint="entrada",
        amount_confidence="alta",
        date_confidence="media",
    ),
    "ilegible": _extraction(document_type="ilegible"),
    "con avisos": _extraction(amount="mil", date="ayer", account_last4="12"),
}


@pytest.mark.parametrize("extraction", EXTRACTIONS.values(), ids=EXTRACTIONS.keys())
@pytest.mark.parametrize("kind_hint", [option["id"] for option in KIND_OPTIONS])
async def test_el_borrador_que_manda_el_bot_cumple_el_contrato(httpx_mock, kind_hint, extraction):
    httpx_mock.add_response(status_code=201, json=INTAKE_RESPONSE)

    await _client().create_intake(
        external_ref="wamid.prueba",
        submitted_by=PERSON_ID,
        sha256=SHA256,
        filename="comprobante.pdf",
        kind_hint=kind_hint,
        client_id=CLIENT_ID,
        caption="el pago de hoy",
        extraction=extraction,
    )

    assert _body_errors(INTAKES, json.loads(_sent(httpx_mock, INTAKES).read())) == []


async def test_un_borrador_con_lo_minimo_cumple_el_contrato(httpx_mock):
    httpx_mock.add_response(status_code=201, json=INTAKE_RESPONSE)

    await _client().create_intake(
        external_ref="wamid.prueba", submitted_by=PERSON_ID, sha256=SHA256, filename="foto.jpg"
    )

    assert _body_errors(INTAKES, json.loads(_sent(httpx_mock, INTAKES).read())) == []


# -- La comprobación misma --------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"priority": "urgente"},
        {"created_by": "no-es-un-uuid"},
        {"title": "x" * 256},
        {"title": None},
        {"departamento": "Finanzas"},
    ],
)
def test_un_cuerpo_que_no_cumple_se_detecta(change):
    """Sin esto, un validador mal armado dejaría todo lo de arriba en verde."""
    good = {"title": "t", "description": None, "priority": "alta", "created_by": PERSON_ID, "client_id": None}

    assert _body_errors(TICKETS, good) == []
    assert _body_errors(TICKETS, {**good, **change})
