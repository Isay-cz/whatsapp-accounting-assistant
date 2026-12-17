"""
Mensajes que no se pierden (orden B7): deduplicación atómica en el webhook,
`processed_at` al terminar de procesar y reproceso al arrancar.

Todo aquí escribe con commit, porque el webhook (sin el `get_db` de prueba),
`mark_processed` y `reprocess_pending` abren sus propias sesiones. Lo que se
crea se borra al final a mano, como en test_ticket_creations.py.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, call

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from database import AsyncSessionLocal
import routes.webhook as webhook_module
from main import app
from models.orm import RawMessage, Worker
from services.inbox import reprocess_pending

from .conftest import post_webhook, text_message_payload


@pytest_asyncio.fixture
async def worker_comiteado():
    worker = Worker(
        phone_number=f"52155{uuid.uuid4().int % 100000000:08d}",
        name="Trabajador de la bandeja",
        is_active=True,
        external_user_id=uuid.uuid4(),
    )
    async with AsyncSessionLocal() as db:
        db.add(worker)
        await db.commit()
        await db.refresh(worker)

    yield worker

    async with AsyncSessionLocal() as db:
        await db.execute(RawMessage.__table__.delete().where(RawMessage.worker_id == worker.id))
        await db.execute(Worker.__table__.delete().where(Worker.id == worker.id))
        await db.commit()


@pytest_asyncio.fixture
async def client_real_db(mocked_app_state):
    """Cliente con el `get_db` de verdad: cada request abre su propia
    conexión, que es lo que hace falta para que dos entregas compitan."""
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as ac:
        yield ac


async def _rows(wamid: str) -> list[RawMessage]:
    async with AsyncSessionLocal() as db:
        return list(
            (await db.execute(select(RawMessage).where(RawMessage.wamid == wamid))).scalars()
        )


async def _guardar(
    worker: Worker,
    wamid: str,
    body: str,
    *,
    hace: timedelta = timedelta(0),
    procesado: bool = False,
) -> None:
    """Una fila de `raw_messages` como la deja el webhook, con su payload."""
    received_at = datetime.now(timezone.utc) - hace
    payload = text_message_payload(body, wamid=wamid, from_number=worker.phone_number)
    message = payload["entry"][0]["changes"][0]["value"]["messages"][0]
    async with AsyncSessionLocal() as db:
        db.add(
            RawMessage(
                worker_id=worker.id,
                wamid=wamid,
                body=body,
                payload=message,
                received_at=received_at,
                processed_at=received_at if procesado else None,
            )
        )
        await db.commit()


async def test_mismo_wamid_dos_veces_a_la_vez_deja_una_fila(
    client_real_db, mocked_app_state, worker_comiteado, monkeypatch
):
    """Con SELECT y luego INSERT, las dos entregas pasaban la consulta y la
    segunda moría en 500 por el índice único.

    En un solo event loop las dos peticiones casi nunca se cruzan solas, así
    que la consulta de la whitelist se hace lenta en la base: las dos
    entregas llegan a la vez al punto donde se decide si el mensaje es
    nuevo. Con el webhook anterior, esta prueba da 500."""
    original = webhook_module.active_worker_by_phone_stmt
    monkeypatch.setattr(
        webhook_module,
        "active_worker_by_phone_stmt",
        lambda phone: original(phone).where(text("pg_sleep(0.3) IS NOT NULL")),
    )
    wamid = f"wamid.concurrente.{uuid.uuid4()}"
    payload = text_message_payload("hola", wamid=wamid, from_number=worker_comiteado.phone_number)

    responses = await asyncio.gather(
        post_webhook(client_real_db, payload), post_webhook(client_real_db, payload)
    )

    assert [r.status_code for r in responses] == [200, 200]
    assert len(await _rows(wamid)) == 1
    conversation_flow, _ = mocked_app_state
    conversation_flow.handle_incoming_message.assert_awaited_once()


async def test_el_webhook_marca_el_mensaje_al_terminar_de_procesarlo(
    client_real_db, worker_comiteado
):
    wamid = f"wamid.marcado.{uuid.uuid4()}"
    payload = text_message_payload("hola", wamid=wamid, from_number=worker_comiteado.phone_number)

    response = await post_webhook(client_real_db, payload)

    assert response.status_code == 200
    # ASGITransport espera a las tareas en segundo plano antes de regresar.
    [row] = await _rows(wamid)
    assert row.processed_at is not None


async def test_si_procesar_falla_el_mensaje_queda_sin_marcar(
    client_real_db, mocked_app_state, worker_comiteado
):
    conversation_flow, _ = mocked_app_state
    conversation_flow.handle_incoming_message.side_effect = RuntimeError("Redis caído")
    wamid = f"wamid.fallido.{uuid.uuid4()}"
    payload = text_message_payload("hola", wamid=wamid, from_number=worker_comiteado.phone_number)

    try:
        await post_webhook(client_real_db, payload)
    except RuntimeError:
        pass  # ASGITransport deja salir el error de la tarea en segundo plano

    [row] = await _rows(wamid)
    assert row.processed_at is None


async def test_al_arrancar_se_reprocesa_lo_pendiente_en_orden(worker_comiteado):
    prefijo = f"wamid.pendiente.{uuid.uuid4()}"
    await _guardar(worker_comiteado, f"{prefijo}.2", "segundo", hace=timedelta(minutes=5))
    await _guardar(worker_comiteado, f"{prefijo}.1", "primero", hace=timedelta(minutes=10))
    await _guardar(worker_comiteado, f"{prefijo}.listo", "ya procesado", procesado=True)
    await _guardar(worker_comiteado, f"{prefijo}.viejo", "de hace dos horas", hace=timedelta(hours=2))
    flow = AsyncMock()

    await reprocess_pending(flow)

    phone = worker_comiteado.phone_number
    assert flow.handle_incoming_message.await_args_list == [
        call(phone, "primero", wamid=f"{prefijo}.1"),
        call(phone, "segundo", wamid=f"{prefijo}.2"),
    ]
    for sufijo in ("1", "2"):
        [row] = await _rows(f"{prefijo}.{sufijo}")
        assert row.processed_at is not None
    # El de hace dos horas ya perdió su contexto: no se toca.
    [viejo] = await _rows(f"{prefijo}.viejo")
    assert viejo.processed_at is None


async def test_un_mensaje_que_falla_al_reprocesar_no_detiene_a_los_demas(worker_comiteado):
    prefijo = f"wamid.reintento.{uuid.uuid4()}"
    await _guardar(worker_comiteado, f"{prefijo}.1", "falla", hace=timedelta(minutes=2))
    await _guardar(worker_comiteado, f"{prefijo}.2", "pasa", hace=timedelta(minutes=1))
    flow = AsyncMock()

    async def handle(phone, text, wamid=None):
        if text == "falla":
            raise RuntimeError("Redis caído")

    flow.handle_incoming_message.side_effect = handle

    reprocessed = await reprocess_pending(flow)

    assert reprocessed == 1
    [fallido] = await _rows(f"{prefijo}.1")
    [bueno] = await _rows(f"{prefijo}.2")
    assert fallido.processed_at is None
    assert bueno.processed_at is not None
