"""
Orden M6: la pista de cliente. Lo que el trabajador escribe con la tanda de
comprobantes abierta (desde que llega el archivo hasta que sale la pregunta) no se
vuelve un ticket: es la pista con la que se busca el cliente. Con coincidencias, la
pregunta ya es la lista; sin ellas, se dice y se pregunta normal. Nunca se escoge
el cliente solo (decisión #5).
"""

import asyncio

from models.schemas import BufferedMessage, ClientSearchResult
from services.buffer import session as session_module
from services.buffer.keys import buffer_key, media_batch_closing_key, media_batch_key
from services.conversation.orchestrator import (
    ASK_KIND_TEXT,
    KIND_OPTIONS,
    NO_CLIENT_OPTION_ID,
    hint_not_found_text,
    received_list_text,
    received_text,
)
from services.media import batch as media_batch

from .conftest import wait_for
from .test_intake_conversation import _item, _texts, make_flow

BAJIO = ClientSearchResult(id="cliente-1", name="Comercial del Bajío")


async def _buffered(redis_client, phone: str) -> str:
    return " ".join(str(entry) for entry in await redis_client.lrange(buffer_key(phone), 0, -1))


async def _send_one(flow, intakes, phone: str, item: dict) -> None:
    """Lo que hace `inbox` con un archivo: abre la ventana, lo baja y sube, la suelta."""
    intakes.upload.return_value = item
    await flow.media_arriving(phone)
    try:
        await flow.on_media_received(phone, object())
    finally:
        await flow.media_settled(phone)


# -- El texto con la tanda abierta es la pista ----------------------------------------


async def test_el_nombre_escrito_enseguida_saca_la_lista_sin_pedir_el_nombre(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client, search_results=[BAJIO])
    phone = "16315551401"
    item = _item()

    # El texto llega mientras el archivo todavía se baja.
    await flow.media_arriving(phone)
    await flow.handle_incoming_message(phone, "bajio", wamid="wamid.pista.1")
    assert await _buffered(redis_client, phone) == ""  # no es un ticket
    intakes.upload.return_value = item
    await flow.on_media_received(phone, object())
    await flow.media_settled(phone)

    await wait_for(lambda: meta.send_list.await_count == 1, message="no salió la lista")
    ticket_system.search_clients.assert_awaited_once_with("bajio")
    body, options = meta.send_list.await_args.args[1], meta.send_list.await_args.args[2]
    assert body == received_list_text([item])
    assert [o["id"] for o in options] == ["cliente-1", NO_CLIENT_OPTION_ID]
    assert _texts(meta) == []  # sin «Escribe el nombre»

    # Se confirma en la lista y sigue con el tipo, como siempre.
    await flow.handle_interactive_reply(phone, "cliente-1")
    meta.send_buttons.assert_awaited_with(phone, ASK_KIND_TEXT, KIND_OPTIONS)
    await flow.handle_interactive_reply(phone, "pago")
    intakes.create_drafts.assert_awaited_once_with(
        phone, [item], client_id="cliente-1", kind_hint="pago"
    )
    ticket_system.create_ticket.assert_not_awaited()


async def test_el_texto_con_la_tanda_esperando_tambien_es_pista(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client, search_results=[BAJIO])
    phone = "16315551402"
    await _send_one(flow, intakes, phone, _item())
    assert await redis_client.exists(media_batch_key(phone)) == 1  # la tanda espera sus 5 s

    await flow.handle_incoming_message(phone, "bajio")

    await wait_for(lambda: meta.send_list.await_count == 1, message="no salió la lista")
    assert await _buffered(redis_client, phone) == ""


async def test_la_pista_sin_coincidencias_se_dice_y_pregunta_normal(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)  # nadie coincide
    phone = "16315551403"
    item = _item()
    await flow.media_arriving(phone)
    await flow.handle_incoming_message(phone, "Comercial del Bajio con error")
    intakes.upload.return_value = item
    await flow.on_media_received(phone, object())
    await flow.media_settled(phone)

    await wait_for(lambda: meta.send_text.await_count == 1, message="no preguntó")
    assert _texts(meta) == [hint_not_found_text([item], "Comercial del Bajio con error")]
    meta.send_list.assert_not_awaited()
    assert await _buffered(redis_client, phone) == ""  # tampoco se volvió ticket
    state = await session_module.get_session(redis_client, phone)
    assert state["kind"] == "intake" and state["step"] == "awaiting_client"


async def test_varias_pistas_buscan_primero_la_mas_reciente(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    ticket_system.search_clients.side_effect = lambda q: [BAJIO] if q == "bajio" else []
    phone = "16315551404"
    await flow.media_arriving(phone)
    await flow.handle_incoming_message(phone, "es del cliente")
    await flow.handle_incoming_message(phone, "bajio")
    intakes.upload.return_value = _item()
    await flow.on_media_received(phone, object())
    await flow.media_settled(phone)

    await wait_for(lambda: meta.send_list.await_count == 1, message="no salió la lista")
    assert ticket_system.search_clients.await_args_list[0].args == ("bajio",)


# -- El pie de foto ---------------------------------------------------------------------


async def test_el_pie_de_foto_es_pista(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client, search_results=[BAJIO])
    phone = "16315551405"
    await _send_one(flow, intakes, phone, {**_item(), "caption": "bajio"})

    await wait_for(lambda: meta.send_list.await_count == 1, message="no salió la lista")
    ticket_system.search_clients.assert_awaited_once_with("bajio")


async def test_el_texto_le_gana_al_pie_de_foto(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    ticket_system.search_clients.side_effect = lambda q: [BAJIO] if q == "bajio" else []
    phone = "16315551406"
    await flow.media_arriving(phone)
    await flow.handle_incoming_message(phone, "bajio")
    intakes.upload.return_value = {**_item(), "caption": "pago de la luz"}
    await flow.on_media_received(phone, object())
    await flow.media_settled(phone)

    await wait_for(lambda: meta.send_list.await_count == 1, message="no salió la lista")
    assert [c.args[0] for c in ticket_system.search_clients.await_args_list] == ["bajio"]


async def test_un_pie_de_foto_que_no_es_cliente_no_dice_no_encontre(redis_client):
    """El pie puede ser «pago de la luz»: sin coincidencias se pregunta como siempre."""
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551407"
    item = {**_item(), "caption": "pago de la luz"}
    await _send_one(flow, intakes, phone, item)

    await wait_for(lambda: meta.send_text.await_count == 1, message="no preguntó")
    assert _texts(meta) == [received_text([item])]


# -- Lo que no cambia --------------------------------------------------------------------


async def test_sin_tanda_el_texto_sigue_siendo_ticket(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551408"

    await flow.handle_incoming_message(phone, "necesito una constancia")

    assert "necesito una constancia" in await _buffered(redis_client, phone)


async def test_con_otra_conversacion_en_curso_el_texto_no_es_pista(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551409"
    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.t9", body="un ticket")])
    await flow.handle_incoming_message(phone, "nadie")  # el ticket pasa a prioridad
    await flow.media_arriving(phone)

    await flow.handle_incoming_message(phone, "otro asunto")

    assert "otro asunto" in await _buffered(redis_client, phone)
    assert await media_batch.pop_hints(redis_client, phone) == []
    await flow.media_settled(phone)


async def test_si_la_busqueda_falla_se_pregunta_normal(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    ticket_system.search_clients.side_effect = RuntimeError("el sistema de tickets no responde")
    phone = "16315551410"
    item = _item()
    await flow.media_arriving(phone)
    await flow.handle_incoming_message(phone, "bajio")
    intakes.upload.return_value = item
    await flow.on_media_received(phone, object())
    await flow.media_settled(phone)

    await wait_for(lambda: meta.send_text.await_count == 1, message="no preguntó")
    assert _texts(meta) == [received_text([item])]  # no «No encontré»: no se pudo buscar


# -- Nada se pierde ----------------------------------------------------------------------


async def test_si_el_archivo_no_entra_la_pista_vuelve_a_ser_mensaje(redis_client):
    """Un sticker o una subida fallida no forman tanda: el texto sigue su camino."""
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551411"
    await flow.media_arriving(phone)
    await flow.handle_incoming_message(phone, "necesito una constancia", wamid="wamid.t11")
    intakes.upload.return_value = None  # no se pudo subir
    await flow.on_media_received(phone, object())

    await flow.media_settled(phone)

    assert "necesito una constancia" in await _buffered(redis_client, phone)
    assert "wamid.t11" in await _buffered(redis_client, phone)  # el vínculo de #20
    assert await redis_client.exists("bot:pending:media_batch:16315551411") == 0


async def test_con_otra_conversacion_al_cerrar_las_pistas_siguen_su_camino(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551412"
    await media_batch.push_hint(redis_client, phone, "un pendiente", "wamid.t12", 5)
    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.t12b", body="un ticket")])
    item = _item()

    await flow.on_media_batch_close(phone, [item])

    intakes.create_drafts.assert_awaited_once_with(phone, [item])
    assert "un pendiente" in await _buffered(redis_client, phone)


async def test_lo_que_llega_mientras_sale_la_pregunta_es_la_respuesta(redis_client):
    """La tanda ya salió de Redis y se está buscando con el pie de foto: un texto en
    ese momento espera a la pregunta y entra como respuesta, no como ticket."""
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    phone = "16315551413"
    searching = asyncio.Event()
    release = asyncio.Event()

    async def search(q):
        if q == "pago de la luz":
            searching.set()
            await release.wait()
            return []
        return [BAJIO] if q == "bajio" else []

    ticket_system.search_clients.side_effect = search
    await redis_client.set(media_batch_closing_key(phone), "1", ex=30)  # lo pone el vigilante
    closing = asyncio.create_task(
        flow.on_media_batch_close(phone, [{**_item(), "caption": "pago de la luz"}])
    )
    await searching.wait()

    await flow.handle_incoming_message(phone, "bajio")
    release.set()
    await closing

    meta.send_list.assert_awaited_once()  # la respuesta ya buscó y ofreció
    assert await _buffered(redis_client, phone) == ""
    await redis_client.delete(media_batch_closing_key(phone))


async def test_al_arrancar_las_pistas_sin_tanda_vuelven_al_buffer(redis_client):
    flow, meta, ticket_system, intakes = make_flow(redis_client)
    orphan, waiting = "16315551414", "16315551415"
    await media_batch.push_hint(redis_client, orphan, "texto suelto", "wamid.t14", 5)
    await media_batch.push_hint(redis_client, waiting, "bajio", "wamid.t15", 5)
    await media_batch.push_item(redis_client, waiting, _item(), 30)  # su tanda sigue

    released = await flow.release_orphan_hints()

    assert released == 1
    assert "texto suelto" in await _buffered(redis_client, orphan)
    assert [h["text"] for h in await media_batch.pop_hints(redis_client, waiting)] == ["bajio"]
    await redis_client.delete(media_batch_key(waiting), "bot:markers:media_batch:" + waiting)
