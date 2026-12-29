"""
Orden M3: la conversación de los comprobantes. Una tanda de archivos se pregunta una
vez (cliente, con el mismo mecanismo que los tickets, y tipo con tres botones) y
cada archivo es su propio borrador. Si nadie contesta, el borrador se crea igual.
"""

import asyncio
import json
import uuid
from unittest.mock import ANY, AsyncMock

from models.orm import Worker
from models.schemas import BufferedMessage, ClientSearchResult, CreatedTicket
from services.buffer import session as session_module
from services.conversation.orchestrator import (
    ASK_KIND_TEXT,
    ConversationFlow,
    KIND_OPTIONS,
    received_text,
)
from services.llm.base import ExtractionResult
from services.media import batch as media_batch

from .conftest import wait_for


class FakeSettings:
    buffer_ttl_seconds = 1
    client_response_timeout_seconds = 30
    priority_response_timeout_seconds = 30
    creation_retry_window_seconds = 60
    media_batch_seconds = 1


def _item(n: int = 1) -> dict:
    return {
        "log_id": str(uuid.uuid4()),
        "wamid": f"wamid.media.{n}.{uuid.uuid4().hex[:6]}",
        "sha256": f"{n:064x}",
        "filename": f"foto-{n}.jpg",
        "caption": None,
        "extraction": None,
        "external_user_id": "11111111-1111-1111-1111-111111111111",
    }


def make_flow(redis_client, settings=FakeSettings, search_results=None):
    worker = Worker(
        id=uuid.uuid4(),
        phone_number="16315551181",
        name="Trabajador",
        is_active=True,
        external_user_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
    )
    llm = AsyncMock()
    llm.extract_title.return_value = ExtractionResult(title="Título", source="llm")
    meta = AsyncMock()
    ticket_system = AsyncMock()
    ticket_system.search_clients.return_value = search_results or []
    ticket_system.create_ticket.return_value = CreatedTicket(id="ticket-1", ticket_number=482)
    intakes = AsyncMock()

    async def worker_lookup(phone):
        return worker

    flow = ConversationFlow(
        redis=redis_client,
        settings=settings(),
        llm=llm,
        meta=meta,
        ticket_system=ticket_system,
        worker_lookup=worker_lookup,
        record_creation=AsyncMock(),
        intakes=intakes,
    )
    return flow, meta, ticket_system, intakes


def _texts(meta) -> list[str]:
    return [c.args[1] for c in meta.send_text.await_args_list]


# -- Un archivo, de punta a punta ----------------------------------------------------


async def test_un_comprobante_pregunta_cliente_y_tipo_y_crea_el_borrador(redis_client):
    flow, meta, ticket_system, intakes = make_flow(
        redis_client, search_results=[ClientSearchResult(id="cliente-1", name="Comercial del Bajío")]
    )
    phone = "16315551301"
    item = _item()

    await flow.on_media_batch_close(phone, [item])
    meta.send_text.assert_awaited_with(phone, received_text([item]))

    # El texto durante la espera de cliente es la respuesta, como en tickets.
    await flow.handle_incoming_message(phone, "bajio")
    ticket_system.search_clients.assert_awaited_once_with("bajio")
    meta.send_list.assert_awaited_once()

    await flow.handle_interactive_reply(phone, "cliente-1")
    meta.send_buttons.assert_awaited_with(phone, ASK_KIND_TEXT, KIND_OPTIONS)

    await flow.handle_interactive_reply(phone, "cobro")
    intakes.create_drafts.assert_awaited_once_with(
        phone, [item], client_id="cliente-1", kind_hint="cobro"
    )
    assert await session_module.get_session(redis_client, phone) is None
    ticket_system.create_ticket.assert_not_awaited()


async def test_sin_coincidencias_pasa_directo_al_tipo(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551302"
    await flow.on_media_batch_close(phone, [_item()])

    await flow.handle_incoming_message(phone, "nadie")

    meta.send_list.assert_not_awaited()
    meta.send_buttons.assert_awaited_with(phone, ASK_KIND_TEXT, KIND_OPTIONS)


async def test_un_tipo_que_no_se_ofrecio_se_ignora(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551303"
    await flow.on_media_batch_close(phone, [_item()])
    await flow.handle_incoming_message(phone, "nadie")

    await flow.handle_interactive_reply(phone, "alta")  # un botón viejo de prioridad

    intakes.create_drafts.assert_not_awaited()
    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_kind"


# -- Vencimientos: el borrador se crea igual ---------------------------------------------


async def test_si_nadie_contesta_se_crea_sin_cliente_y_desconocido(redis_client):
    class Quick(FakeSettings):
        client_response_timeout_seconds = 1
        priority_response_timeout_seconds = 1

    flow, meta, ticket_system, intakes = make_flow(redis_client, settings=Quick)
    phone = "16315551304"
    item = _item()

    await flow.on_media_batch_close(phone, [item])

    await wait_for(lambda: intakes.create_drafts.await_count == 1, message="no se creó el borrador")
    intakes.create_drafts.assert_awaited_once_with(
        phone, [item], client_id=None, kind_hint="desconocido"
    )
    meta.send_buttons.assert_awaited_with(phone, ASK_KIND_TEXT, KIND_OPTIONS)  # sí se preguntó


async def test_con_cliente_y_sin_tipo_se_crea_con_el_cliente(redis_client):
    class QuickKind(FakeSettings):
        priority_response_timeout_seconds = 1

    flow, meta, ticket_system, intakes = make_flow(
        redis_client,
        settings=QuickKind,
        search_results=[ClientSearchResult(id="cliente-1", name="Comercial del Bajío")],
    )
    phone = "16315551305"
    await flow.on_media_batch_close(phone, [_item()])
    await flow.handle_incoming_message(phone, "bajio")
    await flow.handle_interactive_reply(phone, "cliente-1")

    await wait_for(lambda: intakes.create_drafts.await_count == 1, message="no se creó el borrador")
    assert intakes.create_drafts.await_args.kwargs == {
        "client_id": "cliente-1",
        "kind_hint": "desconocido",
    }


# -- La tanda ----------------------------------------------------------------------


async def test_tres_fotos_seguidas_se_preguntan_una_vez(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551306"
    items = [_item(n) for n in range(3)]
    intakes.upload.side_effect = items

    for _ in items:
        await flow.on_media_received(phone, object())

    await wait_for(lambda: meta.send_text.await_count == 1, message="no preguntó")
    await asyncio.sleep(1.2)  # y no vuelve a preguntar
    assert _texts(meta) == ["Recibí 3 comprobantes. ¿De qué cliente son? Escribe el nombre."]
    state = await session_module.get_session(redis_client, phone)
    assert [i["wamid"] for i in state["items"]] == [i["wamid"] for i in items]


async def test_si_no_se_pudo_subir_no_entra_a_la_tanda(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    intakes.upload.return_value = None  # ya se le avisó al trabajador

    await flow.on_media_received("16315551307", object())

    assert await redis_client.exists("bot:media_batch:16315551307") == 0


async def test_mas_de_diez_se_vuelven_dos_tandas(redis_client, monkeypatch):
    closed = []

    async def on_close(phone, items):
        closed.append(len(items))

    async def free(phone):
        return False

    phone = "16315551308"
    for n in range(12):
        await media_batch.push_item(redis_client, phone, _item(n), 1)
    await media_batch.spawn_watcher_if_needed(redis_client, phone, 1, on_close, free)

    await wait_for(lambda: len(closed) == 2, timeout=8, message="no cerró las dos tandas")
    assert closed == [10, 2]


async def test_una_foto_que_tarda_en_leerse_entra_a_la_misma_tanda(redis_client, monkeypatch):
    """M4: la lectura tarda segundos. Si una de tres fotos reenviadas juntas tarda
    más que la ventana de la tanda, la tanda la espera: una sola pregunta."""
    monkeypatch.setattr(media_batch, "HOLD_SECONDS", 0.3)
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551311"
    fast, slow = _item(1), _item(2)
    release = asyncio.Event()

    async def upload(phone, received):
        if received == "lenta":
            await release.wait()
            return slow
        return fast

    intakes.upload.side_effect = upload
    slow_task = asyncio.create_task(flow.on_media_received(phone, "lenta"))
    await flow.on_media_received(phone, "rápida")

    await asyncio.sleep(1.8)  # la ventana (1 s) ya pasó: sin la lenta habría cerrado
    assert meta.send_text.await_count == 0
    release.set()
    await slow_task

    await wait_for(lambda: meta.send_text.await_count == 1, message="no preguntó")
    assert _texts(meta) == ["Recibí 2 comprobantes. ¿De qué cliente son? Escribe el nombre."]
    assert await redis_client.exists("bot:pending:media_batch:16315551311") == 0


class _OtherPhotoBeforeDelete:
    """Un Redis en el que otra foto alcanza a entrar justo antes de cada `DELETE`
    suelto: vuelve segura una carrera que en la vida real dura milisegundos."""

    def __init__(self, redis, arrive):
        self._redis = redis
        self._arrive = arrive
        self.arrived = False

    def __getattr__(self, name):
        return getattr(self._redis, name)

    async def arrive(self):
        if not self.arrived:
            self.arrived = True
            await self._arrive()

    async def delete(self, *keys):
        await self.arrive()
        return await self._redis.delete(*keys)


async def test_terminar_una_foto_no_borra_la_marca_de_otra_que_entra(redis_client):
    phone = "16315551313"
    redis = _OtherPhotoBeforeDelete(
        redis_client, lambda: media_batch.mark_pending(redis_client, phone)
    )
    await media_batch.mark_pending(redis_client, phone)

    await media_batch.unmark_pending(redis, phone)
    await redis.arrive()

    assert await media_batch.has_pending(redis_client, phone)
    await media_batch.unmark_pending(redis_client, phone)
    assert await redis_client.exists(f"bot:pending:media_batch:{phone}") == 0


async def test_una_foto_que_entra_al_cerrar_la_tanda_no_se_pierde(redis_client):
    phone = "16315551314"
    first, second = _item(1), _item(2)
    redis = _OtherPhotoBeforeDelete(
        redis_client, lambda: media_batch.push_item(redis_client, phone, second, 1)
    )
    closed: list[dict] = []

    async def on_close(phone, items):
        closed.extend(items)

    await redis_client.rpush(f"bot:media_batch:{phone}", json.dumps(first))
    await media_batch.spawn_watcher_if_needed(redis, phone, 0, on_close, AsyncMock(return_value=False))

    await wait_for(lambda: len(closed) == 2, message="se perdió una foto")
    assert closed == [first, second]


async def test_si_la_subida_falla_no_deja_la_tanda_esperando(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    intakes.upload.side_effect = RuntimeError("se cayó")

    try:
        await flow.on_media_received("16315551312", object())
    except RuntimeError:
        pass

    assert await redis_client.exists("bot:pending:media_batch:16315551312") == 0


async def test_un_comprobante_espera_a_que_termine_el_ticket_en_curso(redis_client, monkeypatch):
    """Con una sesión de ticket activa, la tanda espera; al crearse el ticket, se
    pregunta por los comprobantes."""
    monkeypatch.setattr(media_batch, "HOLD_SECONDS", 0.3)
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551309"
    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.t1", body="necesito un CFDI")])
    await flow.handle_incoming_message(phone, "nadie")  # ticket: pasa a prioridad
    intakes.upload.return_value = _item()

    await flow.on_media_received(phone, object())
    await asyncio.sleep(1.5)  # la tanda ya habría cerrado
    assert "Recibí 1 comprobante." not in " ".join(_texts(meta))

    await flow.handle_interactive_reply(phone, "alta")  # el ticket se crea
    await wait_for(
        lambda: any(t.startswith("Recibí 1 comprobante") for t in _texts(meta)),
        message="no preguntó por el comprobante",
    )
    state = await session_module.get_session(redis_client, phone)
    assert state["kind"] == "intake"


async def test_si_la_otra_conversacion_no_termina_se_crea_sin_preguntar(redis_client, monkeypatch):
    monkeypatch.setattr(media_batch, "HOLD_SECONDS", 0.1)
    monkeypatch.setattr(media_batch, "MAX_HOLDS", 3)
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551310"
    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.t2", body="otro asunto")])
    item = _item()
    intakes.upload.return_value = item

    await flow.on_media_received(phone, object())

    await wait_for(lambda: intakes.create_drafts.await_count == 1, message="se perdió la tanda")
    intakes.create_drafts.assert_awaited_once_with(phone, [item])
    state = await session_module.get_session(redis_client, phone)
    assert state["kind"] == "ticket"  # la sesión del ticket sigue


async def test_un_bloque_de_texto_que_reemplaza_la_tanda_no_la_pierde(redis_client):
    """B8: después de esperar, un bloque de texto reemplaza la sesión. Si era de
    comprobantes, sus borradores se crean con lo que se alcanzó a contestar."""
    flow, meta, ticket_system, intakes = make_flow(
        redis_client, search_results=[ClientSearchResult(id="cliente-1", name="Comercial del Bajío")]
    )
    phone = "16315551311"
    item = _item()
    await flow.on_media_batch_close(phone, [item])
    await flow.handle_incoming_message(phone, "bajio")
    await flow.handle_interactive_reply(phone, "cliente-1")  # falta el tipo

    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.t3", body="otro tema")])

    intakes.create_drafts.assert_awaited_once_with(
        phone, [item], client_id="cliente-1", kind_hint="desconocido"
    )
    flow._record_creation.assert_not_awaited()  # no es un ticket fallido
    state = await session_module.get_session(redis_client, phone)
    assert state["kind"] == "ticket"  # la sesión nueva es la del bloque de texto


# -- Los mensajes ----------------------------------------------------------------------


def test_lo_que_se_contesta_al_recibir():
    read = {
        **_item(),
        "extraction": {"document_type": "transferencia", "amount": "12500.00", "date": "2026-11-05"},
    }
    assert received_text([read]) == (
        "Recibí 1 comprobante: Transferencia · $12,500.00 · 05/11/2026. "
        "¿De qué cliente es? Escribe el nombre."
    )
    assert received_text([_item()]) == "Recibí 1 comprobante. ¿De qué cliente es? Escribe el nombre."
    assert all(len(option["title"]) <= 20 for option in KIND_OPTIONS)


async def test_una_sesion_de_antes_de_m3_sigue_siendo_de_ticket(redis_client):
    """Una sesión sin `kind` es de tickets: después del cliente pide prioridad."""
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551312"
    legacy = {
        "step": "awaiting_client",
        "title": "Título",
        "messages": ["mensaje"],
        "wamids": ["wamid.0"],
        "worker_id": str(uuid.uuid4()),
        "external_user_id": "11111111-1111-1111-1111-111111111111",
        "attempt_id": str(uuid.uuid4()),
    }
    await session_module.start_session(redis_client, phone, legacy, 30)

    await flow.handle_incoming_message(phone, "nadie")

    meta.send_buttons.assert_awaited_with(phone, "¿Qué prioridad tiene?", ANY)
