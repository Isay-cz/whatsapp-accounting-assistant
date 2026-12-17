import asyncio
import logging
import uuid
from typing import Any, Awaitable, Callable

from redis.asyncio import Redis

from config import Settings
from models.orm import Worker
from models.schemas import (
    BufferedMessage,
    CreationStatus,
    ExtractedEntities,
    Priority,
    TicketCreationLog,
)
from services.buffer import message_buffer, session
from services.buffer.keys import finish_lock_key, media_batch_key
from services.llm.base import LLMExtractor
from services.media import batch as media_batch
from services.media.receiver import ReceivedMedia
from services.media.submitter import IntakeSubmitter
from services.meta import LIST_ROW_DESCRIPTION_MAX, LIST_ROW_TITLE_MAX, MetaClient, truncate
from services.ticket_system import TicketSystemClient

from .description import build_description

logger = logging.getLogger(__name__)

STEP_AWAITING_CLIENT = "awaiting_client"
STEP_AWAITING_PRIORITY = "awaiting_priority"
# Tras un fallo al crear el ticket: la sesión espera un toque de prioridad
# durante `creation_retry_window_seconds` (orden B8). Al vencer no se
# reintenta solo (decisión #21).
STEP_AWAITING_RETRY = "awaiting_retry"
# Pasos en los que un toque de prioridad crea el ticket.
_PRIORITY_STEPS = frozenset({STEP_AWAITING_PRIORITY, STEP_AWAITING_RETRY})

# Qué es la sesión (orden M3): un bloque de texto que será ticket, o una tanda de
# comprobantes que serán borradores de la bandeja de Finanzas. Una sesión sin
# `kind` (escrita antes de M3) es de tickets. La pregunta de cliente es la misma;
# después del cliente, un ticket pide prioridad y una tanda, el tipo.
SESSION_TICKET = "ticket"
SESSION_INTAKE = "intake"
STEP_AWAITING_KIND = "awaiting_kind"

# Los ids son los valores de `kind_hint` del contrato; los títulos caben en 20.
KIND_OPTIONS = [
    {"id": "cobro", "title": "Cobro a cliente"},
    {"id": "pago", "title": "Pago o gasto"},
    {"id": "desconocido", "title": "No sé"},
]
VALID_KINDS = frozenset(option["id"] for option in KIND_OPTIONS)
DEFAULT_KIND = "desconocido"
ASK_KIND_TEXT = "¿Es un cobro a un cliente o un pago o gasto del despacho?"

_DOCUMENT_TYPES = {
    "transferencia": "Transferencia",
    "deposito": "Depósito",
    "ticket_compra": "Ticket de compra",
    "factura": "Factura",
}


def _receipt_summary(extraction: dict | None) -> str:
    """«Transferencia · $12,500.00 · 05/11/2026», de lo que leyó el modelo (M4)."""
    if not extraction:
        return ""
    parts = []
    kind = _DOCUMENT_TYPES.get(extraction.get("document_type") or "")
    if kind:
        parts.append(kind)
    amount = extraction.get("amount")
    if amount:
        whole, _, cents = str(amount).partition(".")
        parts.append(f"${int(whole):,}.{(cents or '00')[:2]}" if whole.isdigit() else str(amount))
    day = extraction.get("date")
    if day and len(day) == 10:
        parts.append(f"{day[8:10]}/{day[5:7]}/{day[0:4]}")
    return " · ".join(parts)


def _received_head(items: list[dict]) -> str:
    if len(items) == 1:
        summary = _receipt_summary(items[0].get("extraction"))
        return f"Recibí 1 comprobante: {summary}." if summary else "Recibí 1 comprobante."
    return f"Recibí {len(items)} comprobantes."


def _is_or_are(items: list[dict]) -> str:
    return "es" if len(items) == 1 else "son"


def received_text(items: list[dict]) -> str:
    """Lo primero que se le contesta al trabajador por una tanda."""
    return f"{_received_head(items)} ¿De qué cliente {_is_or_are(items)}? Escribe el nombre."


def received_list_text(items: list[dict]) -> str:
    """Con pista de cliente que encontró algo (orden M6): va con la lista."""
    return f"{_received_head(items)} ¿De cuál de estos clientes {_is_or_are(items)}?"


# Lo que se repite de la pista en «No encontré…»: lo justo para reconocerla.
HINT_ECHO_MAX = 60


def hint_not_found_text(items: list[dict], hint: str) -> str:
    """La pista escrita no encontró a nadie (orden M6): se dice, y se pregunta normal.
    Así, si no era un nombre de cliente, el trabajador lo ve y lo vuelve a mandar."""
    return (
        f"{_received_head(items)} No encontré un cliente «{truncate(hint, HINT_ECHO_MAX)}». "
        f"¿De qué cliente {_is_or_are(items)}? Escribe el nombre."
    )


# Cuántas búsquedas hace una pista como máximo: los textos (el más reciente
# primero) y después los pies de foto.
MAX_HINT_SEARCHES = 3

PRIORITY_OPTIONS = [
    {"id": Priority.alta.value, "title": "Alta"},
    {"id": Priority.media.value, "title": "Media"},
    {"id": Priority.baja.value, "title": "Baja"},
]
DEFAULT_PRIORITY = Priority.media.value
VALID_PRIORITIES = frozenset(p.value for p in Priority)

# Opción fija que acompaña siempre a las coincidencias de clientes. Existe para
# que el trabajador pueda decir "es trabajo interno" de inmediato, en vez de
# tener que dejar pasar el timeout para conseguir lo mismo.
NO_CLIENT_OPTION_ID = "__sin_cliente__"
NO_CLIENT_OPTION_TITLE = "Sin cliente"
# Tope de coincidencias: 9 + "Sin cliente" = los 10 que permite la lista
# interactiva de WhatsApp.
MAX_CLIENT_MATCHES = 9

# Candado de `_finish` (decisión #23). Cubre de sobra el POST de 10 s y los
# mensajes a Meta; si un proceso muere con él puesto, se suelta solo.
FINISH_LOCK_SECONDS = 30

ASK_PRIORITY_TEXT = "¿Qué prioridad tiene?"
RETRY_EXPIRED_TEXT = (
    "No se pudo crear el ticket y venció el tiempo para reintentar. Tus "
    "mensajes quedaron registrados en el bot: avisa a un administrador."
)
SESSION_REPLACED_TEXT = (
    "Tu ticket anterior no se llegó a crear: lo reemplazaron tus mensajes "
    "nuevos. Si lo necesitas, vuelve a mandarlo."
)
# Lo que se anota en `ticket_creations` cuando un bloque nuevo reemplaza a
# una sesión que no terminó (orden B8).
SESSION_REPLACED_ERROR = "sesión reemplazada"


def creation_failed_text(retry_window_seconds: int) -> str:
    minutes = max(1, retry_window_seconds // 60)
    return (
        "No se pudo crear el ticket ahora mismo. Tus mensajes no se perdieron: "
        f"vuelve a elegir la prioridad en los próximos {minutes} minutos para "
        "reintentar."
    )
NO_EXTERNAL_USER_TEXT = (
    "No se pudo crear el ticket: tu usuario no está vinculado al sistema de "
    "tickets todavía. Avisa a un administrador."
)


def _without_repeated_wamids(messages: list[BufferedMessage]) -> list[BufferedMessage]:
    """Un mensaje puede entrar dos veces al buffer: si el proceso cae después
    de bufferizarlo y antes de marcarlo procesado, el arranque lo vuelve a
    meter (orden B7). Se queda la primera aparición; los que no traen `wamid`
    (formato viejo del buffer) no se tocan."""
    seen: set[str] = set()
    unique: list[BufferedMessage] = []
    for message in messages:
        if message.wamid:
            if message.wamid in seen:
                continue
            seen.add(message.wamid)
        unique.append(message)
    return unique


def _client_option(client_id: str, name: str) -> dict[str, str]:
    """Fila de la lista para un cliente. WhatsApp rechaza el mensaje completo
    si un título pasa de su límite, así que el nombre se recorta; cuando se
    recortó, el nombre completo va en la descripción, que es lo que distingue
    a dos razones sociales que empiezan igual."""
    title = truncate(name, LIST_ROW_TITLE_MAX)
    option = {"id": client_id, "title": title}
    if title != name.strip():
        option["description"] = truncate(name, LIST_ROW_DESCRIPTION_MAX)
    return option


WorkerLookup = Callable[[str], Awaitable[Worker | None]]
CreationRecorder = Callable[[TicketCreationLog], Awaitable[None]]


class ConversationFlow:
    """Orquesta el flujo post-buffer (paso 3 en adelante del flujo end-to-end
    de CLAUDE.md): extracción de título y entidades, confirmación de cliente,
    prioridad y creación del ticket. Usa `services/buffer` para el estado de
    sesión (`bot:session:{phone}`) con el mismo mecanismo de TTL que el
    buffer de mensajes.

    No conoce SQLAlchemy: lo que necesita de la base entra por
    `worker_lookup` y `record_creation`, igual que el resto de sus
    dependencias."""

    def __init__(
        self,
        redis: Redis,
        settings: Settings,
        llm: LLMExtractor,
        meta: MetaClient,
        ticket_system: TicketSystemClient,
        worker_lookup: WorkerLookup,
        record_creation: CreationRecorder,
        intakes: IntakeSubmitter | None = None,
    ):
        self._redis = redis
        self._settings = settings
        self._llm = llm
        self._meta = meta
        self._ticket_system = ticket_system
        self._worker_lookup = worker_lookup
        self._record_creation = record_creation
        # Los comprobantes (M2, M3). Sin él (pruebas de tickets), no hay tandas.
        self._intakes = intakes

    @property
    def step_timeout_handlers(self) -> dict[str, session.OnTimeout]:
        return {
            STEP_AWAITING_CLIENT: self._on_client_timeout,
            STEP_AWAITING_PRIORITY: self._on_priority_timeout,
            STEP_AWAITING_RETRY: self._on_retry_timeout,
            STEP_AWAITING_KIND: self._on_kind_timeout,
        }

    async def session_in_progress(self, phone: str) -> bool:
        """Lo consulta el buffer antes de cerrar un bloque (orden B8): con
        una sesión en curso, el bloque nuevo espera en vez de pisarla."""
        return await session.get_session(self._redis, phone) is not None

    # -- Entrada desde el webhook --------------------------------------

    async def handle_incoming_message(self, phone: str, text: str, wamid: str | None = None) -> None:
        """Punto de entrada único para un mensaje de texto ya validado
        contra la whitelist. Decide si es la respuesta a la pregunta de cliente
        en curso, la pista de cliente de una tanda abierta (orden M6) o un
        mensaje nuevo a bufferizar."""
        state = await session.get_session(self._redis, phone)
        if state is not None and state.get("step") == STEP_AWAITING_CLIENT:
            await self._handle_client_reply(phone, text)
            return
        # Solo sin otra conversación: con una en curso, el texto es de ella.
        if (
            state is None
            and self._intakes is not None
            and await media_batch.is_open(self._redis, phone)
        ):
            await media_batch.push_hint(
                self._redis, phone, text, wamid, self._settings.media_batch_seconds
            )
            logger.info("Texto de %s guardado como pista de cliente de la tanda", phone)
            return
        await self._to_buffer(phone, text, wamid)

    async def _to_buffer(self, phone: str, text: str, wamid: str | None) -> None:
        await message_buffer.push_message(
            self._redis, phone, text, self._settings.buffer_ttl_seconds, wamid=wamid
        )
        await message_buffer.spawn_watcher_if_needed(
            self._redis,
            phone,
            self._settings.buffer_ttl_seconds,
            self.on_buffer_close,
            self.session_in_progress,
        )

    async def handle_interactive_reply(self, phone: str, reply_id: str) -> None:
        """Respuesta a una lista o botones — `reply_id` es el id real (UUID
        de cliente, o valor de prioridad) que el bot puso al armar la
        opción, nunca texto libre."""
        state = await session.get_session(self._redis, phone)
        if state is None:
            return
        step = state.get("step")
        # El `reply_id` se valida contra lo que este paso ofreció. Un botón
        # viejo sigue vivo en el chat: sin esto, tocar «Alta» de un ticket
        # anterior mientras se espera el cliente dejaba `client_id = "alta"`,
        # y cada intento de crear el ticket daba 422.
        if step == STEP_AWAITING_CLIENT:
            if reply_id == NO_CLIENT_OPTION_ID:
                client_id = None
            elif reply_id in state.get("client_options", []):
                client_id = reply_id
            else:
                logger.info(
                    "Respuesta ignorada para %s: %r no es un cliente ofrecido en esta sesión",
                    phone,
                    reply_id,
                )
                return
            await self._after_client(phone, state, client_id)
        elif step == STEP_AWAITING_KIND:
            if reply_id not in VALID_KINDS:
                logger.info("Respuesta ignorada para %s: %r no es un tipo", phone, reply_id)
                return
            await self._finish_intake(phone, state, kind=reply_id)
        elif step in _PRIORITY_STEPS:
            if reply_id not in VALID_PRIORITIES:
                logger.info(
                    "Respuesta ignorada para %s: %r no es una prioridad", phone, reply_id
                )
                return
            await self._finish(phone, state, priority=reply_id)

    # -- Cierre de buffer -------------------------------------------------

    async def on_buffer_close(self, phone: str, messages: list[BufferedMessage]) -> None:
        messages = _without_repeated_wamids(messages)
        worker = await self._worker_lookup(phone)
        if worker is None:
            logger.warning(
                "Buffer cerrado para %s pero ya no está en la whitelist activa; se descarta.",
                phone,
            )
            return

        await self._replace_unfinished_session(phone)

        bodies = [m.body for m in messages]
        result = await self._llm.extract_title(bodies)
        state: dict[str, Any] = {
            "kind": SESSION_TICKET,
            "step": STEP_AWAITING_CLIENT,
            "title": result.title,
            "entities": result.entities.model_dump(mode="json") if result.entities else None,
            "messages": bodies,
            # Los wamids viajan en la sesión para poder vincular después las
            # filas de `raw_messages` con el ticket (decisión #20).
            "wamids": [m.wamid for m in messages if m.wamid],
            "worker_id": str(worker.id),
            "external_user_id": str(worker.external_user_id) if worker.external_user_id else None,
            # Llave de idempotencia del bloque (decisión #23): se manda como
            # `Idempotency-Key` y se repite en cada reintento, así que un
            # ticket que sí se creó aunque el bot dejara de esperar no se
            # crea dos veces.
            "attempt_id": str(uuid.uuid4()),
        }
        await session.start_session(
            self._redis, phone, state, self._settings.client_response_timeout_seconds
        )
        await session.spawn_timeout_watcher(
            self._redis,
            phone,
            self._settings.client_response_timeout_seconds,
            STEP_AWAITING_CLIENT,
            self._on_client_timeout,
        )
        await self._meta.send_text(phone, "¿A qué cliente corresponde? Escribe el nombre.")

    async def _replace_unfinished_session(self, phone: str) -> None:
        """El buffer ya esperó a que terminara la sesión anterior (hasta dos
        minutos) y sigue ahí: el bloque nuevo la reemplaza, pero el anterior
        queda en la bitácora como fallido y se le avisa al trabajador. Antes
        se pisaba en silencio (orden B8).

        Toma el candado de `_finish`: si justo se está creando el ticket
        anterior, se deja terminar."""
        lock = finish_lock_key(phone)
        for _ in range(FINISH_LOCK_SECONDS):
            if await self._redis.set(lock, "1", nx=True, ex=FINISH_LOCK_SECONDS):
                break
            await asyncio.sleep(1)
        else:
            logger.warning("El candado de creación de %s no se soltó; se reemplaza igual", phone)
        try:
            previous = await session.get_session(self._redis, phone)
            if previous is None:
                return
            logger.warning(
                "Bloque nuevo de %s reemplaza una sesión sin terminar (paso %s)",
                phone,
                previous.get("step"),
            )
            await session.clear_session(self._redis, phone)
            if previous.get("kind") == SESSION_INTAKE:
                # Una tanda de comprobantes no se pierde: sus borradores se crean
                # con lo que ya se haya contestado (M3).
                await self._submit_intake(phone, previous, previous.get("client_id"), DEFAULT_KIND)
                return
            # Si ya había fallado, su intento ya está en la bitácora.
            if previous.get("step") != STEP_AWAITING_RETRY:
                await self._log(
                    previous,
                    self._entities_from(previous),
                    # Aún no se había elegido: se anota la que se habría
                    # puesto por default.
                    previous.get("priority") or DEFAULT_PRIORITY,
                    CreationStatus.failed,
                    error=SESSION_REPLACED_ERROR,
                )
            await self._meta.send_text(phone, SESSION_REPLACED_TEXT)
        finally:
            await self._redis.delete(lock)

    # -- Confirmación de cliente -------------------------------------------

    async def _handle_client_reply(self, phone: str, text: str) -> None:
        state = await session.get_session(self._redis, phone)
        if state is None or state.get("step") != STEP_AWAITING_CLIENT:
            return

        results = await self._ticket_system.search_clients(text)
        if not results:
            # Sin coincidencias no hay nada que escoger: una lista con solo
            # "Sin cliente" no le aporta nada al trabajador.
            await self._after_client(phone, state, None)
            return

        # Siempre se pregunta, incluso con una sola coincidencia: escogerla
        # automáticamente sería adivinar, y un cliente mal asignado en
        # silencio es peor que un ticket sin cliente (CLAUDE.md, decisión #5).
        options = [_client_option(r.id, r.name) for r in results[:MAX_CLIENT_MATCHES]]
        # Lo ofrecido queda en la sesión: es contra lo que se valida la
        # respuesta. Se acumula, porque si el trabajador escribe otro nombre
        # la lista anterior sigue en su chat y tocarla es una elección válida.
        #
        # La sesión se vuelve a leer: la búsqueda sale a la red, y si mientras
        # tanto venció la espera de cliente el flujo ya pasó a prioridad.
        # Escribir el estado de antes lo regresaría a un paso sin vigilante.
        state = await session.get_session(self._redis, phone)
        if state is None or state.get("step") != STEP_AWAITING_CLIENT:
            logger.info("La espera de cliente de %s venció durante la búsqueda", phone)
            return
        offered = set(state.get("client_options", [])) | {o["id"] for o in options}
        await session.update_session(
            self._redis, phone, {**state, "client_options": sorted(offered)}
        )
        options.append({"id": NO_CLIENT_OPTION_ID, "title": NO_CLIENT_OPTION_TITLE})

        # Siempre por lista, también con una o dos coincidencias: el título de
        # un botón admite 20 caracteres y no tiene descripción, y más de la
        # mitad de los clientes reales no cabe ahí.
        await self._meta.send_list(phone, "¿Cuál de estos clientes?", options)
        # se mantiene en STEP_AWAITING_CLIENT — la respuesta llega por
        # handle_interactive_reply con el client_id real como `id`

    async def _on_client_timeout(self, phone: str, state: dict[str, Any]) -> None:
        await self._after_client(phone, state, None)

    async def _after_client(
        self, phone: str, state: dict[str, Any], client_id: str | None
    ) -> None:
        """Con el cliente decidido: un ticket pide prioridad; una tanda, el tipo."""
        if state.get("kind", SESSION_TICKET) == SESSION_INTAKE:
            await self._ask_kind(phone, state, client_id)
        else:
            await self._ask_priority(phone, state, client_id=client_id)

    # -- Prioridad ----------------------------------------------------------

    async def _ask_priority(self, phone: str, state: dict[str, Any], client_id: str | None) -> None:
        state = {**state, "step": STEP_AWAITING_PRIORITY, "client_id": client_id}
        await session.start_session(
            self._redis, phone, state, self._settings.priority_response_timeout_seconds
        )
        await session.spawn_timeout_watcher(
            self._redis,
            phone,
            self._settings.priority_response_timeout_seconds,
            STEP_AWAITING_PRIORITY,
            self._on_priority_timeout,
        )
        await self._meta.send_buttons(phone, ASK_PRIORITY_TEXT, PRIORITY_OPTIONS)

    async def _on_priority_timeout(self, phone: str, state: dict[str, Any]) -> None:
        await self._finish(phone, state, priority=DEFAULT_PRIORITY)

    # -- Creación del ticket -------------------------------------------------

    async def _finish(self, phone: str, state: dict[str, Any], priority: str) -> None:
        """Crea el ticket de la sesión una sola vez (decisión #23).

        Un doble toque, o el toque que coincide con el vencimiento de la
        prioridad, llega aquí dos veces a la vez: el candado deja pasar a uno y
        el otro sale sin hacer nada. Ya con el candado se vuelve a leer la
        sesión, porque quien llega justo después de que el primero terminó trae
        el estado de antes: si la sesión ya no existe, cambió de paso o es de
        otro bloque, ese ticket ya se resolvió.
        """
        lock = finish_lock_key(phone)
        if not await self._redis.set(lock, "1", nx=True, ex=FINISH_LOCK_SECONDS):
            logger.info("Creación de ticket ya en curso para %s; se ignora", phone)
            return
        try:
            current = await session.get_session(self._redis, phone)
            if (
                current is None
                or current.get("step") not in _PRIORITY_STEPS
                or current.get("attempt_id") != state.get("attempt_id")
            ):
                logger.info("La sesión de %s ya se resolvió; no se crea otro ticket", phone)
                return
            if not current.get("attempt_id"):
                # Sesión escrita por una versión anterior del bot: la llave se
                # genera aquí y se guarda antes de llamar, para que un
                # reintento la repita.
                current = {**current, "attempt_id": str(uuid.uuid4())}
                await session.update_session(self._redis, phone, current)
            await self._create_ticket(phone, current, priority)
        finally:
            await self._redis.delete(lock)

    async def _create_ticket(self, phone: str, state: dict[str, Any], priority: str) -> None:
        entities = self._entities_from(state)
        created_by = state.get("external_user_id")

        if not created_by:
            logger.error(
                "No se puede crear el ticket para %s: el worker no tiene "
                "external_user_id. Normalmente lo llena el poll de la whitelist; "
                "revisar que ese trabajador tenga whatsapp_phone en el sistema de "
                "tickets y que el sync esté corriendo.",
                phone,
            )
            # Aquí sí se cierra la sesión: reintentar no arreglaría nada
            # mientras no cambie el roster del otro lado.
            await session.clear_session(self._redis, phone)
            await self._log(
                state,
                entities,
                priority,
                CreationStatus.failed,
                error="worker sin external_user_id",
            )
            await self._meta.send_text(phone, NO_EXTERNAL_USER_TEXT)
            return

        description = build_description(state.get("messages", []), entities)
        try:
            # El departamento no se manda: lo deriva el sistema de tickets del
            # departamento de `created_by` (CLAUDE.md, decisión #8).
            ticket = await self._ticket_system.create_ticket(
                title=state["title"],
                description=description,
                priority=priority,
                created_by=created_by,
                client_id=state.get("client_id"),
                idempotency_key=state["attempt_id"],
            )
        except Exception as exc:
            logger.exception("Falló POST /internal/tickets para %s", phone)
            await self._log(state, entities, priority, CreationStatus.failed, error=str(exc))
            # La sesión NO se borra: si se borrara, el bloque de mensajes se
            # perdería y el trabajador se quedaría sin saber que su ticket no
            # existe (CLAUDE.md, decisión #21). Pasa al paso de reintento, con
            # su propia ventana y su vigilante (orden B8): antes solo se
            # renovaba el TTL, sin vigilante, y a los 90 s el bloque se perdía
            # en silencio. Un segundo fallo renueva la ventana; el vigilante
            # que ya corría la respeta.
            window = self._settings.creation_retry_window_seconds
            retry_state = {**state, "step": STEP_AWAITING_RETRY, "priority": priority}
            await session.start_session(self._redis, phone, retry_state, window)
            await session.spawn_timeout_watcher(
                self._redis, phone, window, STEP_AWAITING_RETRY, self._on_retry_timeout
            )
            await self._meta.send_text(phone, creation_failed_text(window))
            await self._meta.send_buttons(phone, ASK_PRIORITY_TEXT, PRIORITY_OPTIONS)
            return

        await session.clear_session(self._redis, phone)
        await self._log(
            state,
            entities,
            priority,
            CreationStatus.created,
            external_ticket_id=ticket.id,
            ticket_number=ticket.ticket_number,
        )
        await self._meta.send_text(phone, f"Ticket #{ticket.ticket_number} creado")

    async def _on_retry_timeout(self, phone: str, state: dict[str, Any]) -> None:
        """Venció la ventana de reintento: se avisa y se cierra la sesión, sin
        otra llamada al sistema de tickets (decisión #21). El intento fallido
        ya quedó en `ticket_creations`.

        Con el candado de `_finish`: si justo ahora un toque está
        reintentando, se deja terminar; si vuelve a fallar, abre otra
        ventana."""
        lock = finish_lock_key(phone)
        if not await self._redis.set(lock, "1", nx=True, ex=FINISH_LOCK_SECONDS):
            logger.info("Reintento en curso para %s al vencer la ventana; se deja terminar", phone)
            return
        try:
            current = await session.get_session(self._redis, phone)
            if (
                current is None
                or current.get("step") != STEP_AWAITING_RETRY
                or current.get("attempt_id") != state.get("attempt_id")
            ):
                return
            await session.clear_session(self._redis, phone)
            await self._meta.send_text(phone, RETRY_EXPIRED_TEXT)
        finally:
            await self._redis.delete(lock)

    # -- Comprobantes (orden M3) -----------------------------------------------

    async def media_arriving(self, phone: str) -> None:
        """Llegó el mensaje de un archivo y todavía no se baja (orden M6): desde ya
        la tanda cuenta como abierta, para que un texto rápido sea su pista y no
        un ticket. Siempre va en pareja con `media_settled`."""
        if self._intakes is not None:
            await media_batch.mark_pending(self._redis, phone)

    async def media_settled(self, phone: str) -> None:
        """El archivo ya entró a la tanda, o no entró (rechazado, falló). Si con eso
        no queda tanda, las pistas no eran de nadie: siguen su camino normal."""
        if self._intakes is None:
            return
        await media_batch.unmark_pending(self._redis, phone)
        try:
            if await media_batch.is_open(self._redis, phone):
                return
            for hint in await media_batch.pop_hints(self._redis, phone):
                await self._to_buffer(phone, hint["text"], hint.get("wamid"))
        except Exception:
            logger.exception("No se pudieron soltar las pistas de %s", phone)

    async def release_orphan_hints(self) -> int:
        """Al arrancar, después de recuperar las tandas: las pistas de un teléfono
        sin tanda guardada vuelven al buffer. Un contador de pendientes que dejó el
        proceso anterior no cuenta, por eso se mira la tanda y no `is_open`."""
        released = 0
        for phone in await media_batch.phones_with_hints(self._redis):
            if await self._redis.exists(media_batch_key(phone)):
                continue
            for hint in await media_batch.pop_hints(self._redis, phone):
                await self._to_buffer(phone, hint["text"], hint.get("wamid"))
                released += 1
        return released

    async def on_media_received(self, phone: str, received: ReceivedMedia) -> None:
        """Un comprobante ya bajado (M1): se sube y se lee en seguida (M2, M4) y
        entra a la tanda del trabajador. La pregunta se hace al cerrar la tanda."""
        if self._intakes is None:
            return
        ttl = self._settings.media_batch_seconds
        # Mientras se sube y se lee (M4), la tanda en curso no cierra sin él.
        await media_batch.mark_pending(self._redis, phone)
        try:
            item = await self._intakes.upload(phone, received)
            if item is None:
                return  # no se pudo subir: ya se avisó
            await media_batch.push_item(self._redis, phone, item, ttl)
        finally:
            await media_batch.unmark_pending(self._redis, phone)
        await media_batch.spawn_watcher_if_needed(
            self._redis, phone, ttl, self.on_media_batch_close, self.session_in_progress
        )

    async def on_media_batch_close(self, phone: str, items: list[dict]) -> None:
        """Una tanda cerrada: se pregunta el cliente. Si después de esperar (hasta 5
        minutos) sigue otra conversación en curso, los borradores se crean sin
        preguntar: no se pierde nada y Finanzas los acomoda."""
        if self._intakes is None or not items:
            return
        hints = await media_batch.pop_hints(self._redis, phone)
        if await self.session_in_progress(phone):
            logger.info("Tanda de %s sin preguntar: otra conversación sigue en curso", phone)
            await self._intakes.create_drafts(phone, items)
            # Sin pregunta no hay a qué darle la pista: los textos siguen su camino.
            for hint in hints:
                await self._to_buffer(phone, hint["text"], hint.get("wamid"))
            return
        state: dict[str, Any] = {
            "kind": SESSION_INTAKE,
            "step": STEP_AWAITING_CLIENT,
            "items": items,
            "attempt_id": str(uuid.uuid4()),
        }
        typed = [hint["text"].strip() for hint in reversed(hints)]
        options, searched = await self._search_hint(typed, items)
        if options:
            # Lo ofrecido queda en la sesión: es contra lo que se valida el toque.
            state["client_options"] = sorted(option["id"] for option in options)
        await session.start_session(
            self._redis, phone, state, self._settings.client_response_timeout_seconds
        )
        await session.spawn_timeout_watcher(
            self._redis,
            phone,
            self._settings.client_response_timeout_seconds,
            STEP_AWAITING_CLIENT,
            self._on_client_timeout,
        )
        if options:
            # Nunca se escoge solo, ni con una coincidencia (decisión #5): se confirma.
            options.append({"id": NO_CLIENT_OPTION_ID, "title": NO_CLIENT_OPTION_TITLE})
            await self._meta.send_list(phone, received_list_text(items), options)
        elif typed and searched:
            await self._meta.send_text(phone, hint_not_found_text(items, typed[0]))
        else:
            await self._meta.send_text(phone, received_text(items))
        # Lo que se escribió mientras salía la pregunta es la respuesta: la sesión
        # ya espera cliente, así que entra como cualquier respuesta.
        for hint in await media_batch.pop_hints(self._redis, phone):
            await self.handle_incoming_message(phone, hint["text"], wamid=hint.get("wamid"))

    async def _search_hint(
        self, typed: list[str], items: list[dict]
    ) -> tuple[list[dict] | None, bool]:
        """Busca el cliente con la pista (orden M6): los textos, el más reciente
        primero, y luego los pies de foto. La primera búsqueda con coincidencias
        gana. Regresa también si se pudo buscar: una búsqueda que falla no detiene
        la pregunta, pero tampoco se le dice al trabajador «No encontré»."""
        candidates: list[str] = []
        captions = [(item.get("caption") or "").strip() for item in items]
        for text in [*typed, *captions]:
            if text and text not in candidates:
                candidates.append(text)
        for text in candidates[:MAX_HINT_SEARCHES]:
            try:
                results = await self._ticket_system.search_clients(text)
            except Exception:
                logger.warning("La búsqueda de la pista de cliente falló; se pregunta normal")
                return None, False
            if results:
                options = [_client_option(r.id, r.name) for r in results[:MAX_CLIENT_MATCHES]]
                return options, True
        return None, True

    async def _ask_kind(self, phone: str, state: dict[str, Any], client_id: str | None) -> None:
        state = {**state, "step": STEP_AWAITING_KIND, "client_id": client_id}
        timeout = self._settings.priority_response_timeout_seconds
        await session.start_session(self._redis, phone, state, timeout)
        await session.spawn_timeout_watcher(
            self._redis, phone, timeout, STEP_AWAITING_KIND, self._on_kind_timeout
        )
        await self._meta.send_buttons(phone, ASK_KIND_TEXT, KIND_OPTIONS)

    async def _on_kind_timeout(self, phone: str, state: dict[str, Any]) -> None:
        await self._finish_intake(phone, state, kind=DEFAULT_KIND)

    async def _finish_intake(self, phone: str, state: dict[str, Any], kind: str) -> None:
        """Crea los borradores de la tanda una sola vez: mismo candado y relectura que
        `_finish` (decisión #23), porque un toque y el vencimiento pueden coincidir."""
        lock = finish_lock_key(phone)
        if not await self._redis.set(lock, "1", nx=True, ex=FINISH_LOCK_SECONDS):
            logger.info("Borradores ya en curso para %s; se ignora", phone)
            return
        try:
            current = await session.get_session(self._redis, phone)
            if (
                current is None
                or current.get("kind") != SESSION_INTAKE
                or current.get("step") != STEP_AWAITING_KIND
                or current.get("attempt_id") != state.get("attempt_id")
            ):
                logger.info("La tanda de %s ya se resolvió", phone)
                return
            await session.clear_session(self._redis, phone)
            await self._submit_intake(phone, current, current.get("client_id"), kind)
        finally:
            await self._redis.delete(lock)

    async def _submit_intake(
        self, phone: str, state: dict[str, Any], client_id: str | None, kind: str
    ) -> None:
        if self._intakes is None:
            return
        await self._intakes.create_drafts(
            phone, state.get("items", []), client_id=client_id, kind_hint=kind
        )

    @staticmethod
    def _entities_from(state: dict[str, Any]) -> ExtractedEntities | None:
        raw = state.get("entities")
        if not raw:
            return None
        try:
            return ExtractedEntities(**raw)
        except Exception:
            # Estado de sesión escrito por una versión anterior del bot, o
            # corrupto: el ticket se crea igual, sin encabezado de entidades.
            logger.warning("Entidades ilegibles en la sesión de un ticket; se ignoran")
            return None

    async def _log(
        self,
        state: dict[str, Any],
        entities: ExtractedEntities | None,
        priority: str,
        status: CreationStatus,
        external_ticket_id: str | None = None,
        ticket_number: int | None = None,
        error: str | None = None,
    ) -> None:
        """La bitácora nunca puede tumbar el flujo: cuando el ticket ya se
        creó, una falla al registrarlo no debe propagarse hacia arriba y
        provocar un segundo intento."""
        worker_id = state.get("worker_id")
        if not worker_id:
            logger.warning("Sesión sin worker_id; no se registra en ticket_creations")
            return
        try:
            await self._record_creation(
                TicketCreationLog(
                    worker_id=worker_id,
                    wamids=state.get("wamids", []),
                    title=state.get("title", ""),
                    entities=entities,
                    priority=priority,
                    client_id=state.get("client_id"),
                    status=status,
                    external_ticket_id=external_ticket_id,
                    ticket_number=ticket_number,
                    error=error,
                )
            )
        except Exception:
            logger.exception("No se pudo registrar el intento en ticket_creations")
