"""El cliente HTTP hacia `POST /internal/tickets` y la idempotencia (decisión
#23, orden B5; su pareja es la O3 de cgho-ops)."""

import httpx
import pytest

from services.ticket_system.client import TicketSystemClient

BASE_URL = "http://ticket-system.test"
CREATE_TICKET_URL = f"{BASE_URL}/internal/tickets"
TICKET = {"id": "6f1c2d3e-0000-4000-8000-000000000001", "ticket_number": 482}


def _client() -> TicketSystemClient:
    return TicketSystemClient(base_url=BASE_URL, internal_api_token="token-de-prueba")


async def _create(idempotency_key: str | None = "5b0d3a52-6a6f-4c4e-9d0e-2f1f3a4b5c6d"):
    return await _client().create_ticket(
        title="Cliente pide CFDI",
        description="mensaje",
        priority="media",
        created_by="11111111-1111-1111-1111-111111111111",
        client_id=None,
        idempotency_key=idempotency_key,
    )


@pytest.mark.parametrize("status_code", [200, 201])
async def test_200_y_201_son_exito(httpx_mock, status_code):
    """`201` = se creó; `200` = ya existía con esa llave, aquí está."""
    httpx_mock.add_response(url=CREATE_TICKET_URL, status_code=status_code, json=TICKET)

    ticket = await _create()

    assert ticket.ticket_number == 482


async def test_la_llave_viaja_como_cabecera(httpx_mock):
    httpx_mock.add_response(url=CREATE_TICKET_URL, status_code=201, json=TICKET)

    await _create("5b0d3a52-6a6f-4c4e-9d0e-2f1f3a4b5c6d")

    request = httpx_mock.get_requests()[0]
    assert request.headers["Idempotency-Key"] == "5b0d3a52-6a6f-4c4e-9d0e-2f1f3a4b5c6d"
    assert request.headers["Authorization"] == "Bearer token-de-prueba"
    # La llave no cambia el cuerpo: el contrato es aditivo.
    assert "idempotency_key" not in request.read().decode()


async def test_sin_llave_no_se_manda_la_cabecera(httpx_mock):
    httpx_mock.add_response(url=CREATE_TICKET_URL, status_code=201, json=TICKET)

    await _create(None)

    assert "Idempotency-Key" not in httpx_mock.get_requests()[0].headers


async def test_un_422_sigue_siendo_falla(httpx_mock):
    httpx_mock.add_response(
        url=CREATE_TICKET_URL,
        status_code=422,
        json={"detail": "La llave de idempotencia ya se usó para un ticket de otra persona"},
    )

    with pytest.raises(httpx.HTTPStatusError):
        await _create()
