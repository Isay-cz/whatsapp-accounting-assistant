import asyncio
import uuid
from unittest.mock import ANY, AsyncMock

from models.orm import Worker
from models.schemas import (
    BufferedMessage,
    ClientSearchResult,
    CreatedTicket,
    CreationStatus,
    ExtractedEntities,
    Tramite,
)
from services.buffer import session as session_module
from services.conversation.description import SEPARATOR
from services.conversation.orchestrator import (
    ASK_PRIORITY_TEXT,
    RETRY_EXPIRED_TEXT,
    SESSION_REPLACED_ERROR,
    SESSION_REPLACED_TEXT,
    ConversationFlow,
    creation_failed_text,
)
from services.buffer import message_buffer
from services.llm.base import ExtractionResult

from .conftest import wait_for


class FakeSettings:
    buffer_ttl_seconds = 1
    client_response_timeout_seconds = 1
    priority_response_timeout_seconds = 1
    creation_retry_window_seconds = 1


def make_worker(
    external_user_id="11111111-1111-1111-1111-111111111111",
) -> Worker:
    return Worker(
        id=uuid.uuid4(),
        phone_number="16315551181",
        name="Trabajador",
        is_active=True,
        external_user_id=uuid.UUID(external_user_id) if external_user_id else None,
    )


def block(*bodies: str) -> list[BufferedMessage]:
    """Bloque de buffer con wamids sintéticos — lo que recibe on_buffer_close."""
    return [BufferedMessage(wamid=f"wamid.{i}", body=b) for i, b in enumerate(bodies)]


def make_flow(redis_client, worker, search_results=None):
    llm = AsyncMock()
    llm.extract_title.return_value = ExtractionResult(title="Cliente pide CFDI", source="llm")

    meta = AsyncMock()

    ticket_system = AsyncMock()
    ticket_system.search_clients.return_value = search_results or []
    ticket_system.create_ticket.return_value = CreatedTicket(id="ticket-123", ticket_number=482)

    async def worker_lookup(phone):
        return worker

    recorder = AsyncMock()

    flow = ConversationFlow(
        redis=redis_client,
        settings=FakeSettings(),
        llm=llm,
        meta=meta,
        ticket_system=ticket_system,
        worker_lookup=worker_lookup,
        record_creation=recorder,
    )
    return flow, llm, meta, ticket_system, recorder


async def test_full_happy_path_single_client_match(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="cliente-1", name="Juan Pérez")]
    )

    await flow.on_buffer_close("16315551181", block("necesito mi cfdi de enero"))
    llm.extract_title.assert_awaited_once_with(["necesito mi cfdi de enero"])
    meta.send_text.assert_awaited_with(
        "16315551181", "¿A qué cliente corresponde? Escribe el nombre."
    )

    await flow.handle_incoming_message("16315551181", "Juan Perez")
    ticket_system.search_clients.assert_awaited_once_with("Juan Perez")
    # Una sola coincidencia igual se pregunta: escogerla sola sería adivinar.
    # Y por lista, aunque dos opciones cabrían en botones: el título de un
    # botón no alcanza para el nombre de un cliente.
    meta.send_list.assert_awaited_with(
        "16315551181",
        "¿Cuál de estos clientes?",
        [
            {"id": "cliente-1", "title": "Juan Pérez"},
            {"id": "__sin_cliente__", "title": "Sin cliente"},
        ],
    )

    await flow.handle_interactive_reply("16315551181", "cliente-1")
    await flow.handle_interactive_reply("16315551181", "alta")
    ticket_system.create_ticket.assert_awaited_once_with(
        title="Cliente pide CFDI",
        description="necesito mi cfdi de enero",
        priority="alta",
        created_by="11111111-1111-1111-1111-111111111111",
        client_id="cliente-1",
        # La llave del bloque (decisión #23); su valor lo cubren las pruebas de B5.
        idempotency_key=ANY,
    )
    meta.send_text.assert_awaited_with("16315551181", "Ticket #482 creado")


async def test_sin_cliente_option_creates_ticket_without_client(redis_client):
    """El trabajador puede decir "trabajo interno" sin esperar al timeout."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name="Cliente Uno")]
    )

    await flow.on_buffer_close("16315551195", block("mensaje interno"))
    await flow.handle_incoming_message("16315551195", "Cliente")
    await flow.handle_interactive_reply("16315551195", "__sin_cliente__")
    await flow.handle_interactive_reply("16315551195", "baja")

    _, kwargs = ticket_system.create_ticket.call_args
    assert kwargs["client_id"] is None


async def test_client_matches_are_capped_at_nine_plus_sin_cliente(redis_client):
    """9 + "Sin cliente" = los 10 que permite la lista interactiva de WhatsApp."""
    worker = make_worker()
    results = [ClientSearchResult(id=f"c{i}", name=f"Cliente {i}") for i in range(9)]
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker, search_results=results)

    await flow.on_buffer_close("16315551196", block("mensaje"))
    await flow.handle_incoming_message("16315551196", "Cliente")

    _, args, _ = meta.send_list.mock_calls[0]
    options = args[2]
    assert len(options) == 10
    assert options[-1]["id"] == "__sin_cliente__"


async def test_nombre_largo_se_recorta_y_va_completo_en_la_descripcion(redis_client):
    """WhatsApp rechaza la lista entera si un título pasa de 24 caracteres. De
    los clientes reales, más de la mitad pasa: el título se recorta con «…» y
    el nombre completo viaja en la descripción."""
    worker = make_worker()
    largo = "Comercializadora y Distribuidora del Bajío, S.A. de C.V. (Sucursal)"
    assert len(largo) > 60
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client,
        worker,
        search_results=[
            ClientSearchResult(id="c-largo", name=largo),
            ClientSearchResult(id="c-corto", name="Juan Pérez"),
        ],
    )

    await flow.on_buffer_close("16315551197", block("mensaje"))
    await flow.handle_incoming_message("16315551197", "Comercializadora")

    _, args, _ = meta.send_list.mock_calls[0]
    fila_larga, fila_corta, sin_cliente = args[2]
    assert len(fila_larga["title"]) == 24
    assert fila_larga["title"].endswith("…")
    assert fila_larga["description"] == largo
    # Un nombre que cabe no repite su texto en la descripción.
    assert fila_corta == {"id": "c-corto", "title": "Juan Pérez"}
    assert sin_cliente == {"id": "__sin_cliente__", "title": "Sin cliente"}
    meta.send_buttons.assert_not_awaited()


async def test_un_nombre_enorme_tambien_cabe_en_la_descripcion(redis_client):
    worker = make_worker()
    enorme = "Sociedad " + "Agropecuaria " * 12  # > 72 caracteres
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name=enorme)]
    )

    await flow.on_buffer_close("16315551198", block("mensaje"))
    await flow.handle_incoming_message("16315551198", "Sociedad")

    _, args, _ = meta.send_list.mock_calls[0]
    fila = args[2][0]
    assert len(fila["title"]) <= 24
    assert len(fila["description"]) == 72
    assert fila["description"].endswith("…")


async def test_boton_de_prioridad_viejo_no_se_toma_como_cliente(redis_client):
    """Los botones de un ticket anterior siguen en el chat. Tocar «Alta»
    mientras se espera el cliente no puede dejar `client_id = "alta"`."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name="Cliente Uno")]
    )
    phone = "16315551210"

    await flow.on_buffer_close(phone, block("mensaje"))
    antes = await session_module.get_session(redis_client, phone)
    await flow.handle_interactive_reply(phone, "alta")
    assert await session_module.get_session(redis_client, phone) == antes

    # Igual con la lista ya mandada: sigue esperando un cliente de verdad.
    await flow.handle_incoming_message(phone, "Cliente")
    await flow.handle_interactive_reply(phone, "alta")
    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_client"
    assert "client_id" not in state
    ticket_system.create_ticket.assert_not_awaited()


async def test_cliente_que_no_se_ofrecio_se_ignora(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name="Cliente Uno")]
    )
    phone = "16315551211"

    await flow.on_buffer_close(phone, block("mensaje"))
    await flow.handle_incoming_message(phone, "Cliente")
    await flow.handle_interactive_reply(phone, "otro-cliente")

    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_client"
    assert state["client_options"] == ["c1"]


async def test_la_lista_anterior_sigue_valiendo_si_se_busca_otro_nombre(redis_client):
    """Si el trabajador escribe otro nombre, la primera lista sigue en su
    chat: escoger de ella es una elección legítima."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    phone = "16315551212"
    ticket_system.search_clients.side_effect = [
        [ClientSearchResult(id="c1", name="Cliente Uno")],
        [ClientSearchResult(id="c2", name="Cliente Dos")],
    ]

    await flow.on_buffer_close(phone, block("mensaje"))
    await flow.handle_incoming_message(phone, "Uno")
    await flow.handle_incoming_message(phone, "Dos")
    await flow.handle_interactive_reply(phone, "c1")

    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_priority"
    assert state["client_id"] == "c1"


async def test_respuesta_que_no_es_prioridad_se_ignora(redis_client):
    """Tocar un cliente de la lista cuando ya se pregunta la prioridad no
    puede mandar un UUID como prioridad (422 en cada reintento)."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name="Cliente Uno")]
    )
    phone = "16315551213"

    await flow.on_buffer_close(phone, block("mensaje"))
    await flow.handle_incoming_message(phone, "Cliente")
    await flow.handle_interactive_reply(phone, "c1")
    await flow.handle_interactive_reply(phone, "c1")  # doble toque de la lista

    ticket_system.create_ticket.assert_not_awaited()
    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_priority"

    await flow.handle_interactive_reply(phone, "media")
    ticket_system.create_ticket.assert_awaited_once()


async def test_la_busqueda_que_termina_tarde_no_regresa_el_paso(redis_client):
    """Si la espera de cliente vence mientras la búsqueda está en la red, el
    flujo ya pasó a prioridad: la lista no se manda y el paso no retrocede."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    phone = "16315551214"

    async def busqueda_lenta(query):
        state = await session_module.get_session(redis_client, phone)
        await flow._ask_priority(phone, state, client_id=None)  # venció la espera
        return [ClientSearchResult(id="c1", name="Cliente Uno")]

    ticket_system.search_clients.side_effect = busqueda_lenta

    await flow.on_buffer_close(phone, block("mensaje"))
    await flow.handle_incoming_message(phone, "Cliente")

    meta.send_list.assert_not_awaited()
    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_priority"


async def test_zero_client_matches_proceeds_with_null_client(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker, search_results=[])

    await flow.on_buffer_close("16315551190", block("mensaje sin cliente claro"))
    await flow.handle_incoming_message("16315551190", "Cliente Fantasma SA")
    meta.send_buttons.assert_awaited_with("16315551190", "¿Qué prioridad tiene?", ANY)

    await flow.handle_interactive_reply("16315551190", "media")
    _, kwargs = ticket_system.create_ticket.call_args
    assert kwargs["client_id"] is None


async def test_multiple_client_matches_sends_disambiguation_and_keeps_waiting(redis_client):
    worker = make_worker()
    results = [ClientSearchResult(id=f"c{i}", name=f"Cliente {i}") for i in range(4)]
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker, search_results=results)

    await flow.on_buffer_close("16315551191", block("mensaje ambiguo"))
    await flow.handle_incoming_message("16315551191", "Cliente")

    meta.send_list.assert_awaited_once()
    state = await session_module.get_session(redis_client, "16315551191")
    assert state["step"] == "awaiting_client"

    await flow.handle_interactive_reply("16315551191", "c2")
    state = await session_module.get_session(redis_client, "16315551191")
    assert state["step"] == "awaiting_priority"
    assert state["client_id"] == "c2"


async def test_priority_timeout_defaults_to_media(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name="Cliente Uno")]
    )

    await flow.on_buffer_close("16315551192", block("mensaje"))
    await flow.handle_incoming_message("16315551192", "Cliente Uno")  # -> lista de clientes
    await flow.handle_interactive_reply("16315551192", "c1")  # -> pregunta prioridad, timeout 1s

    await asyncio.sleep(1.5)

    ticket_system.create_ticket.assert_awaited_once()
    _, kwargs = ticket_system.create_ticket.call_args
    assert kwargs["priority"] == "media"


async def test_client_timeout_proceeds_with_null_client(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)

    await flow.on_buffer_close("16315551193", block("mensaje"))
    await asyncio.sleep(1.3)  # timeout de la pregunta de cliente

    state = await session_module.get_session(redis_client, "16315551193")
    assert state["step"] == "awaiting_priority"
    assert state["client_id"] is None


async def test_missing_external_user_id_blocks_ticket_creation(redis_client):
    worker = make_worker(external_user_id=None)
    flow, llm, meta, ticket_system, recorder = make_flow(
        redis_client, worker, search_results=[ClientSearchResult(id="c1", name="Cliente Uno")]
    )

    await flow.on_buffer_close("16315551194", block("mensaje"))
    await flow.handle_incoming_message("16315551194", "Cliente Uno")
    await flow.handle_interactive_reply("16315551194", "c1")
    await flow.handle_interactive_reply("16315551194", "alta")

    ticket_system.create_ticket.assert_not_awaited()
    meta.send_text.assert_awaited_with(
        "16315551194",
        "No se pudo crear el ticket: tu usuario no está vinculado al sistema de "
        "tickets todavía. Avisa a un administrador.",
    )


async def test_buffer_close_discards_when_worker_no_longer_active(redis_client):
    llm = AsyncMock()
    meta = AsyncMock()
    ticket_system = AsyncMock()

    async def worker_lookup(phone):
        return None

    flow = ConversationFlow(
        redis=redis_client,
        settings=FakeSettings(),
        llm=llm,
        meta=meta,
        ticket_system=ticket_system,
        worker_lookup=worker_lookup,
        record_creation=AsyncMock(),
    )

    await flow.on_buffer_close("16315551195", block("mensaje"))
    llm.extract_title.assert_not_awaited()
    meta.send_text.assert_not_awaited()


def test_client_has_no_add_department_method():
    """El bot ya no asocia departamentos: los deriva el sistema de tickets a
    partir de created_by (CLAUDE.md, decisión #8)."""
    from services.ticket_system import TicketSystemClient

    assert not hasattr(TicketSystemClient, "add_department")


# -- Bitácora y manejo de fallos (decisiones #20 y #21) --------------------


async def test_creacion_exitosa_queda_registrada_en_la_bitacora(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)

    await flow.on_buffer_close("16315551200", block("primero", "segundo"))
    await flow.handle_incoming_message("16315551200", "Cliente Fantasma")  # 0 coincidencias
    await flow.handle_interactive_reply("16315551200", "alta")

    recorder.assert_awaited_once()
    registro = recorder.call_args.args[0]
    assert registro.status == CreationStatus.created
    assert registro.ticket_number == 482
    assert registro.external_ticket_id == "ticket-123"
    assert registro.worker_id == worker.id
    assert registro.wamids == ["wamid.0", "wamid.1"]  # el bloque completo
    assert registro.priority == "alta"


async def test_fallo_de_creacion_avisa_al_trabajador_y_conserva_la_sesion(redis_client):
    """Decisión #21: la sesión no se borra hasta que el ticket existe. Si se
    borrara, el bloque se perdería y el trabajador no sabría que su ticket
    nunca se creó."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    ticket_system.create_ticket.side_effect = RuntimeError("503 del sistema de tickets")

    await flow.on_buffer_close("16315551201", block("mensaje que no se debe perder"))
    await flow.handle_incoming_message("16315551201", "Cliente Fantasma")
    await flow.handle_interactive_reply("16315551201", "alta")

    # Se avisó, y se volvieron a mandar los botones para reintentar de un toque.
    meta.send_text.assert_awaited_with("16315551201", creation_failed_text(1))
    meta.send_buttons.assert_awaited_with("16315551201", ASK_PRIORITY_TEXT, ANY)

    # La sesión sigue viva y con el bloque intacto.
    state = await session_module.get_session(redis_client, "16315551201")
    assert state is not None
    assert state["step"] == "awaiting_retry"
    assert state["messages"] == ["mensaje que no se debe perder"]

    # Y el intento fallido quedó registrado, que es el caso que si no no deja rastro.
    registro = recorder.call_args.args[0]
    assert registro.status == CreationStatus.failed
    assert "503" in registro.error
    assert registro.ticket_number is None


async def test_reintento_despues_de_un_fallo_crea_el_ticket(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    ticket_system.create_ticket.side_effect = [
        RuntimeError("503 del sistema de tickets"),
        CreatedTicket(id="ticket-999", ticket_number=500),
    ]

    await flow.on_buffer_close("16315551202", block("mensaje"))
    await flow.handle_incoming_message("16315551202", "Cliente Fantasma")
    await flow.handle_interactive_reply("16315551202", "alta")  # falla
    await flow.handle_interactive_reply("16315551202", "alta")  # el trabajador reintenta

    meta.send_text.assert_awaited_with("16315551202", "Ticket #500 creado")
    assert await session_module.get_session(redis_client, "16315551202") is None
    assert [c.args[0].status for c in recorder.call_args_list] == [
        CreationStatus.failed,
        CreationStatus.created,
    ]


async def test_worker_sin_external_user_id_tambien_se_registra(redis_client):
    worker = make_worker(external_user_id=None)
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)

    await flow.on_buffer_close("16315551203", block("mensaje"))
    await flow.handle_incoming_message("16315551203", "Cliente Fantasma")
    await flow.handle_interactive_reply("16315551203", "media")

    registro = recorder.call_args.args[0]
    assert registro.status == CreationStatus.failed
    assert registro.error == "worker sin external_user_id"
    # Aquí sí se cierra la sesión: reintentar no arregla nada hasta que
    # cambie el roster del otro lado.
    assert await session_module.get_session(redis_client, "16315551203") is None


async def test_un_fallo_de_la_bitacora_no_tumba_la_creacion(redis_client):
    """El ticket ya existe: perder la bitácora es malo, pero propagar el
    error haría que el trabajador creyera que falló (y reintentara, creando
    un segundo ticket)."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    recorder.side_effect = RuntimeError("la base de la bitácora está caída")

    await flow.on_buffer_close("16315551204", block("mensaje"))
    await flow.handle_incoming_message("16315551204", "Cliente Fantasma")
    await flow.handle_interactive_reply("16315551204", "media")

    meta.send_text.assert_awaited_with("16315551204", "Ticket #482 creado")


async def test_las_entidades_se_anteponen_a_la_descripcion(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    llm.extract_title.return_value = ExtractionResult(
        title="Cliente pide factura",
        source="llm",
        entities=ExtractedEntities(monto="$12,500", tramite=Tramite.factura),
    )

    await flow.on_buffer_close("16315551205", block("necesita su factura por $12,500"))
    await flow.handle_incoming_message("16315551205", "Cliente Fantasma")
    await flow.handle_interactive_reply("16315551205", "media")

    _, kwargs = ticket_system.create_ticket.call_args
    assert kwargs["description"] == (
        "Datos detectados:\n"
        "• Monto: $12,500\n"
        "• Trámite: Factura\n"
        f"{SEPARATOR}\n"
        "necesita su factura por $12,500"
    )
    # Y la bitácora guarda las entidades, que es lo único de la descripción
    # que no se puede reconstruir desde `raw_messages`.
    assert recorder.call_args.args[0].entities.monto == "$12,500"


# -- Un bloque, un ticket (decisión #23, orden B5) ---------------------------


async def _at_priority(flow, phone: str) -> dict:
    """Lleva un bloque hasta la pregunta de prioridad y devuelve la sesión."""
    await flow.on_buffer_close(phone, block("mensaje"))
    await flow.handle_incoming_message(phone, "Cliente Fantasma")  # sin coincidencias
    state = await session_module.get_session(flow._redis, phone)
    assert state["step"] == "awaiting_priority"
    return state


async def test_cada_bloque_lleva_su_propia_llave(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)

    first = await _at_priority(flow, "16315551210")
    await flow.handle_interactive_reply("16315551210", "alta")
    second = await _at_priority(flow, "16315551210")
    await flow.handle_interactive_reply("16315551210", "alta")

    uuid.UUID(first["attempt_id"])  # es un UUID
    assert first["attempt_id"] != second["attempt_id"]
    keys = [c.kwargs["idempotency_key"] for c in ticket_system.create_ticket.call_args_list]
    assert keys == [first["attempt_id"], second["attempt_id"]]


async def test_dos_finish_simultaneos_crean_un_solo_ticket(redis_client):
    """Doble toque al botón de prioridad: los dos toques llegan a la vez."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)

    async def slow_create(**kwargs):
        await asyncio.sleep(0.2)
        return CreatedTicket(id="ticket-123", ticket_number=482)

    ticket_system.create_ticket.side_effect = slow_create
    await _at_priority(flow, "16315551211")

    await asyncio.gather(
        flow.handle_interactive_reply("16315551211", "alta"),
        flow.handle_interactive_reply("16315551211", "alta"),
    )

    ticket_system.create_ticket.assert_awaited_once()
    confirmaciones = [
        c for c in meta.send_text.call_args_list if c.args[1] == "Ticket #482 creado"
    ]
    assert len(confirmaciones) == 1
    assert recorder.await_count == 1


async def test_el_toque_que_llega_tarde_no_repite_la_confirmacion(redis_client):
    """El segundo toque trae el estado de antes y toma el candado cuando el
    primero ya lo soltó: la sesión ya no existe y no se hace nada."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    stale = await _at_priority(flow, "16315551212")

    await flow._finish("16315551212", stale, priority="alta")
    await flow._finish("16315551212", stale, priority="alta")

    ticket_system.create_ticket.assert_awaited_once()
    assert recorder.await_count == 1


async def test_vencimiento_y_toque_a_la_vez_crean_un_solo_ticket(redis_client):
    """El vencimiento de la prioridad coincide con el toque del trabajador."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)

    async def slow_create(**kwargs):
        await asyncio.sleep(0.2)
        return CreatedTicket(id="ticket-123", ticket_number=482)

    ticket_system.create_ticket.side_effect = slow_create
    state = await _at_priority(flow, "16315551213")

    await asyncio.gather(
        flow._on_priority_timeout("16315551213", state),
        flow.handle_interactive_reply("16315551213", "alta"),
    )

    ticket_system.create_ticket.assert_awaited_once()


async def test_reintento_tras_un_fallo_repite_la_llave(redis_client):
    """El bot dejó de esperar pero el ticket sí se creó: el reintento manda la
    misma llave y el sistema de tickets devuelve el que ya existe."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    ticket_system.create_ticket.side_effect = [
        RuntimeError("ReadTimeout"),
        CreatedTicket(id="ticket-999", ticket_number=500),
    ]
    state = await _at_priority(flow, "16315551214")

    await flow.handle_interactive_reply("16315551214", "alta")  # falla
    await flow.handle_interactive_reply("16315551214", "media")  # reintenta

    keys = [c.kwargs["idempotency_key"] for c in ticket_system.create_ticket.call_args_list]
    assert keys == [state["attempt_id"], state["attempt_id"]]
    meta.send_text.assert_awaited_with("16315551214", "Ticket #500 creado")


async def test_sesion_de_una_version_anterior_recibe_su_llave_y_la_conserva(redis_client):
    """Una sesión escrita antes de B5 no trae `attempt_id`: se genera al crear
    y se guarda, para que un reintento la repita."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    ticket_system.create_ticket.side_effect = [
        RuntimeError("503 del sistema de tickets"),
        CreatedTicket(id="ticket-999", ticket_number=501),
    ]
    legacy = {
        "step": "awaiting_priority",
        "title": "Cliente pide CFDI",
        "entities": None,
        "messages": ["mensaje"],
        "wamids": ["wamid.0"],
        "worker_id": str(worker.id),
        "external_user_id": str(worker.external_user_id),
        "client_id": None,
    }
    await session_module.start_session(redis_client, "16315551215", legacy, 60)

    await flow.handle_interactive_reply("16315551215", "alta")  # falla
    saved = await session_module.get_session(redis_client, "16315551215")
    await flow.handle_interactive_reply("16315551215", "alta")  # reintenta

    keys = [c.kwargs["idempotency_key"] for c in ticket_system.create_ticket.call_args_list]
    uuid.UUID(keys[0])
    assert keys == [saved["attempt_id"], saved["attempt_id"]]
    meta.send_text.assert_awaited_with("16315551215", "Ticket #501 creado")


async def test_wamid_repetido_en_el_bloque_aparece_una_sola_vez(redis_client):
    """Un mensaje puede entrar dos veces al buffer si el proceso cae después
    de bufferizarlo y antes de marcarlo procesado: el arranque lo vuelve a
    meter (orden B7). El bloque se queda con la primera aparición."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    phone = "16315551199"
    bloque = [
        BufferedMessage(wamid="wamid.a", body="necesito mi cfdi"),
        BufferedMessage(wamid="wamid.b", body="de enero"),
        BufferedMessage(wamid="wamid.a", body="necesito mi cfdi"),
    ]

    await flow.on_buffer_close(phone, bloque)
    llm.extract_title.assert_awaited_once_with(["necesito mi cfdi", "de enero"])

    # Cero coincidencias de cliente: pasa directo a prioridad.
    await flow.handle_incoming_message(phone, "nadie")
    await flow.handle_interactive_reply(phone, "media")
    description = ticket_system.create_ticket.await_args.kwargs["description"]
    assert description.count("necesito mi cfdi") == 1
    assert recorder.await_args.args[0].wamids == ["wamid.a", "wamid.b"]


# -- Orden B8: ventana de reintento y sesiones que no se pisan ---------------


def make_retry_flow(redis_client, worker, window, **overrides):
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    settings = {"creation_retry_window_seconds": window, **overrides}
    flow._settings = type("S", (FakeSettings,), settings)()
    return flow, llm, meta, ticket_system, recorder


async def test_toque_dentro_de_la_ventana_de_reintento_crea_el_ticket(redis_client):
    """Antes, tras un fallo la sesión duraba lo mismo que la espera de
    prioridad y sin vigilante. Ahora un toque minutos después todavía crea
    el ticket (aquí, después de que la espera de prioridad habría vencido)."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_retry_flow(redis_client, worker, window=3)
    ticket_system.create_ticket.side_effect = [
        RuntimeError("503 del sistema de tickets"),
        CreatedTicket(id="ticket-777", ticket_number=777),
    ]
    phone = "16315551230"
    await _at_priority(flow, phone)

    await flow.handle_interactive_reply(phone, "alta")  # falla
    meta.send_text.assert_awaited_with(phone, creation_failed_text(3))
    await asyncio.sleep(1.5)
    await flow.handle_interactive_reply(phone, "baja")  # reintenta

    meta.send_text.assert_awaited_with(phone, "Ticket #777 creado")
    assert await session_module.get_session(redis_client, phone) is None


async def test_al_vencer_la_ventana_se_avisa_y_no_se_reintenta_solo(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_retry_flow(redis_client, worker, window=1)
    ticket_system.create_ticket.side_effect = RuntimeError("503 del sistema de tickets")
    phone = "16315551231"
    await _at_priority(flow, phone)

    await flow.handle_interactive_reply(phone, "alta")  # falla

    sent = lambda: [c.args[1] for c in meta.send_text.await_args_list]  # noqa: E731
    await wait_for(lambda: RETRY_EXPIRED_TEXT in sent(), message="no avisó el vencimiento")
    assert await session_module.get_session(redis_client, phone) is None
    ticket_system.create_ticket.assert_awaited_once()  # nunca reintenta solo
    assert [c.args[0].status for c in recorder.await_args_list] == [CreationStatus.failed]


async def test_un_segundo_fallo_abre_otra_ventana(redis_client):
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_retry_flow(redis_client, worker, window=2)
    ticket_system.create_ticket.side_effect = RuntimeError("503 del sistema de tickets")
    phone = "16315551232"
    await _at_priority(flow, phone)

    await flow.handle_interactive_reply(phone, "alta")  # falla: ventana hasta t=2
    await asyncio.sleep(1.2)
    await flow.handle_interactive_reply(phone, "alta")  # falla: ventana hasta t≈3.2
    await asyncio.sleep(1.3)

    state = await session_module.get_session(redis_client, phone)
    assert state is not None and state["step"] == "awaiting_retry"
    sent = lambda: [c.args[1] for c in meta.send_text.await_args_list]  # noqa: E731
    assert RETRY_EXPIRED_TEXT not in sent()
    await wait_for(lambda: RETRY_EXPIRED_TEXT in sent(), message="no avisó el vencimiento")


async def test_bloque_que_cierra_con_una_sesion_en_curso_espera_y_no_la_pisa(
    redis_client, monkeypatch
):
    """El trabajador manda otro mensaje mientras se le pregunta la prioridad
    del bloque anterior: el bloque nuevo espera, el anterior termina su
    ticket y después arranca el nuevo."""
    monkeypatch.setattr(message_buffer, "HOLD_SECONDS", 0.3)
    worker = make_worker()
    # La espera de prioridad, larga: aquí la contesta el trabajador.
    flow, llm, meta, ticket_system, recorder = make_retry_flow(
        redis_client, worker, window=60, priority_response_timeout_seconds=30
    )
    phone = "16315551233"
    await _at_priority(flow, phone)

    await flow.handle_incoming_message(phone, "otro asunto", wamid="wamid.nuevo")
    await asyncio.sleep(1.4)  # el bloque nuevo ya habría cerrado
    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_priority"
    assert state["messages"] == ["mensaje"]

    await flow.handle_interactive_reply(phone, "alta")
    meta.send_text.assert_awaited_with(phone, "Ticket #482 creado")

    await wait_for(lambda: llm.extract_title.await_count == 2, message="el bloque nuevo no cerró")
    state = await session_module.get_session(redis_client, phone)
    assert state["step"] == "awaiting_client"
    assert state["messages"] == ["otro asunto"]
    assert SESSION_REPLACED_TEXT not in [c.args[1] for c in meta.send_text.await_args_list]


async def test_un_texto_que_llega_mientras_se_arma_el_titulo_abre_su_ticket(
    redis_client, monkeypatch
):
    """El caso real: el segundo mensaje llega cuando el modelo está sacando el
    título del primero. Espera a que termine esa conversación y abre la suya."""
    monkeypatch.setattr(message_buffer, "HOLD_SECONDS", 0.3)
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_retry_flow(
        redis_client, worker, window=60, priority_response_timeout_seconds=30
    )
    phone = "16315551234"

    async def extract_title(messages):
        if messages == ["primero"]:
            await flow.handle_incoming_message(phone, "segundo", wamid="wamid.2")
        return ExtractionResult(title="Título", source="llm")

    llm.extract_title.side_effect = extract_title
    await flow.handle_incoming_message(phone, "primero", wamid="wamid.1")

    async def step():
        return (await session_module.get_session(redis_client, phone) or {}).get("step")

    for _ in range(60):  # vence la pregunta de cliente y pasa a la prioridad
        if await step() == "awaiting_priority":
            break
        await asyncio.sleep(0.1)
    await flow.handle_interactive_reply(phone, "alta")
    meta.send_text.assert_awaited_with(phone, "Ticket #482 creado")

    await wait_for(lambda: llm.extract_title.await_count == 2, message="el segundo texto se perdió")
    llm.extract_title.assert_awaited_with(["segundo"])
    state = await session_module.get_session(redis_client, phone)
    assert state["messages"] == ["segundo"]
    assert state["wamids"] == ["wamid.2"]


async def test_sesion_que_no_termina_se_reemplaza_y_queda_en_la_bitacora(redis_client):
    """Agotada la espera del buffer, el bloque nuevo reemplaza la sesión: la
    anterior se registra como fallida y se avisa al trabajador."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_flow(redis_client, worker)
    phone = "16315551234"
    await flow.on_buffer_close(phone, block("bloque viejo"))  # espera cliente

    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.n", body="bloque nuevo")])

    registro = recorder.await_args.args[0]
    assert registro.status == CreationStatus.failed
    assert registro.error == SESSION_REPLACED_ERROR
    assert registro.wamids == ["wamid.0"]
    assert registro.priority == "media"
    meta.send_text.assert_any_await(phone, SESSION_REPLACED_TEXT)
    state = await session_module.get_session(redis_client, phone)
    assert state["messages"] == ["bloque nuevo"]
    assert state["step"] == "awaiting_client"


async def test_sesion_en_reintento_reemplazada_no_se_registra_dos_veces(redis_client):
    """Su fallo ya está en la bitácora: reemplazarla solo avisa."""
    worker = make_worker()
    flow, llm, meta, ticket_system, recorder = make_retry_flow(redis_client, worker, window=60)
    ticket_system.create_ticket.side_effect = RuntimeError("503 del sistema de tickets")
    phone = "16315551235"
    await _at_priority(flow, phone)
    await flow.handle_interactive_reply(phone, "alta")  # falla

    await flow.on_buffer_close(phone, [BufferedMessage(wamid="wamid.n", body="bloque nuevo")])

    assert [c.args[0].error for c in recorder.await_args_list] == ["503 del sistema de tickets"]
    meta.send_text.assert_any_await(phone, SESSION_REPLACED_TEXT)
