import asyncio

from models.schemas import BufferedMessage
from services.buffer import message_buffer

from .conftest import wait_for


def bodies(messages: list[BufferedMessage]) -> list[str]:
    return [m.body for m in messages]


async def test_buffer_closes_and_groups_messages(redis_client):
    closed = []

    async def on_close(phone, messages):
        closed.append((phone, messages))

    phone = "16315551181"
    await message_buffer.push_message(
        redis_client, phone, "hola", ttl_seconds=1, wamid="wamid.1"
    )
    await message_buffer.spawn_watcher_if_needed(redis_client, phone, ttl_seconds=1, on_close=on_close)
    await message_buffer.push_message(
        redis_client, phone, "necesito mi cfdi", ttl_seconds=1, wamid="wamid.2"
    )

    await asyncio.sleep(1.5)

    assert len(closed) == 1
    got_phone, messages = closed[0]
    assert got_phone == phone
    assert bodies(messages) == ["hola", "necesito mi cfdi"]
    # El wamid viaja con el mensaje para poder vincular después la fila de
    # `raw_messages` con el ticket (CLAUDE.md, decisión #20).
    assert [m.wamid for m in messages] == ["wamid.1", "wamid.2"]
    assert await redis_client.exists(f"bot:buffer:{phone}") == 0


async def test_buffer_ttl_refresh_delays_close(redis_client):
    closed = []

    async def on_close(phone, messages):
        closed.append((phone, bodies(messages)))

    phone = "16315551182"
    await message_buffer.push_message(redis_client, phone, "primero", ttl_seconds=1)
    await message_buffer.spawn_watcher_if_needed(redis_client, phone, ttl_seconds=1, on_close=on_close)

    await asyncio.sleep(0.6)
    await message_buffer.push_message(redis_client, phone, "segundo", ttl_seconds=1)  # refresca el TTL

    await asyncio.sleep(0.6)
    assert closed == []  # el refresh debió correr el cierre más adelante

    await asyncio.sleep(0.7)
    assert closed == [(phone, ["primero", "segundo"])]


async def test_spawn_watcher_is_idempotent_per_phone(redis_client):
    call_count = 0

    async def on_close(phone, messages):
        nonlocal call_count
        call_count += 1

    phone = "16315551183"
    await message_buffer.push_message(redis_client, phone, "uno", ttl_seconds=1)
    for _ in range(3):
        await message_buffer.spawn_watcher_if_needed(redis_client, phone, ttl_seconds=1, on_close=on_close)

    await asyncio.sleep(1.5)
    assert call_count == 1


async def test_entradas_en_formato_viejo_no_se_pierden(redis_client):
    """Transición: los bloques que ya estaban en Redis cuando se desplegó el
    cambio de formato traen el texto pelón, sin `wamid`. Duran menos de un
    minuto, pero perder uno es perder un ticket."""
    closed = []

    async def on_close(phone, messages):
        closed.append(messages)

    phone = "16315551184"
    # Escrito a mano tal como lo dejaba la versión anterior de push_message.
    await redis_client.rpush(f"bot:buffer:{phone}", "mensaje del formato viejo")
    await redis_client.set(f"bot:markers:buffer:{phone}", "1", ex=1)
    await message_buffer.spawn_watcher_if_needed(redis_client, phone, ttl_seconds=1, on_close=on_close)

    await asyncio.sleep(1.5)

    assert len(closed) == 1
    assert bodies(closed[0]) == ["mensaje del formato viejo"]
    assert closed[0][0].wamid is None


async def test_con_una_sesion_en_curso_el_bloque_espera(redis_client, monkeypatch):
    """Orden B8: cerrar el bloque con una sesión en curso la pisaría. El
    cierre se pospone mientras `hold` diga que sí."""
    monkeypatch.setattr(message_buffer, "HOLD_SECONDS", 0.3)
    closed = []
    busy = [True, True]

    async def on_close(phone, messages):
        closed.append(bodies(messages))

    async def hold(phone):
        return busy.pop(0) if busy else False

    phone = "16315551188"
    await message_buffer.push_message(redis_client, phone, "nuevo", ttl_seconds=1, wamid="w.1")
    await message_buffer.spawn_watcher_if_needed(redis_client, phone, 1, on_close, hold)

    await asyncio.sleep(1.4)  # cerró la ventana, pero la sesión seguía
    assert closed == []

    await asyncio.sleep(0.6)  # dos esperas de 0.3 s y se liberó
    assert closed == [["nuevo"]]


async def test_la_espera_del_bloque_tiene_tope(redis_client, monkeypatch):
    """Una sesión que no termina no detiene el bloque para siempre: después
    de MAX_HOLDS esperas cierra igual (y el orquestador la reemplaza)."""
    monkeypatch.setattr(message_buffer, "HOLD_SECONDS", 0.1)
    monkeypatch.setattr(message_buffer, "MAX_HOLDS", 3)
    closed = []
    asked = []

    async def on_close(phone, messages):
        closed.append(bodies(messages))

    async def hold(phone):
        asked.append(phone)
        return True

    phone = "16315551189"
    await message_buffer.push_message(redis_client, phone, "nuevo", ttl_seconds=1)
    await message_buffer.spawn_watcher_if_needed(redis_client, phone, 1, on_close, hold)

    await asyncio.sleep(1.8)
    assert closed == [["nuevo"]]
    assert len(asked) == 3


async def test_un_mensaje_que_llega_mientras_se_cierra_el_bloque_se_atiende(redis_client):
    """`on_close` tarda lo que el modelo en armar el título. Un mensaje que
    llegaba en ese rato encontraba el candado puesto, nadie lo esperaba y Redis
    lo borraba al vencer."""
    closed = []
    phone = "16315551190"

    async def on_close(phone, messages):
        closed.append(bodies(messages))
        if len(closed) == 1:
            await message_buffer.push_message(redis_client, phone, "dos", ttl_seconds=1)
            await message_buffer.spawn_watcher_if_needed(redis_client, phone, 1, on_close)

    await message_buffer.push_message(redis_client, phone, "uno", ttl_seconds=1)
    await message_buffer.spawn_watcher_if_needed(redis_client, phone, 1, on_close)

    await wait_for(lambda: len(closed) == 2, message="el segundo mensaje no se atendió")
    assert closed == [["uno"], ["dos"]]
    assert await redis_client.exists(f"bot:buffer:{phone}") == 0


async def test_un_mensaje_que_entra_justo_al_leer_el_bloque_no_se_pierde(redis_client):
    closed = []
    phone = "16315551191"

    class OtherMessageBeforeDelete:
        """Fuerza la carrera: otro mensaje entra justo antes del primer `DELETE`."""

        arrived = False

        def __getattr__(self, name):
            return getattr(redis_client, name)

        async def delete(self, *keys):
            if not self.arrived:
                self.arrived = True
                await message_buffer.push_message(redis_client, phone, "dos", ttl_seconds=1)
            return await redis_client.delete(*keys)

    async def on_close(phone, messages):
        closed.extend(bodies(messages))

    await message_buffer.push_message(redis_client, phone, "uno", ttl_seconds=1)
    await message_buffer.spawn_watcher_if_needed(OtherMessageBeforeDelete(), phone, 1, on_close)

    await wait_for(lambda: len(closed) == 2, message="se perdió un mensaje")
    assert closed == ["uno", "dos"]
