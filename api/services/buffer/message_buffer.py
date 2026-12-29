import asyncio
import json
import logging
from typing import Awaitable, Callable

from redis.asyncio import Redis

from models.schemas import BufferedMessage

from ._tasks import track
from .keys import buffer_key, buffer_lock_key, buffer_marker_key, phone_from_buffer_key, KEY_PREFIX

logger = logging.getLogger(__name__)

OnBufferClose = Callable[[str, list[BufferedMessage]], Awaitable[None]]
# Dice si el bloque debe esperar antes de cerrarse: hoy, si el trabajador
# todavía tiene una sesión en curso (orden B8). Sin ella, cierra siempre.
HoldClose = Callable[[str], Awaitable[bool]]

# Cuánto se pospone el cierre cada vez y cuántas veces, como mucho (2 min):
# cubre de sobra las esperas de cliente y prioridad (60 s cada una). Después
# de eso el bloque cierra igual y la sesión vieja se reemplaza.
HOLD_SECONDS = 15
MAX_HOLDS = 8

# Margen de seguridad sobre el TTL real de los datos: la señal de "cerró el
# debounce" la da el marcador (`buffer_marker_key`), nunca la expiración
# física de la lista de mensajes — si usáramos la misma expiración para
# ambas cosas, el watcher podría despertar justo cuando Redis ya borró el
# contenido junto con la señal, perdiendo el bloque completo.
_STORAGE_SAFETY_MARGIN_SECONDS = 30


async def push_message(
    redis: Redis, phone: str, message: str, ttl_seconds: int, wamid: str | None = None
) -> None:
    """Agrega un mensaje al bloque en curso y refresca la ventana de
    debounce — cada mensaje nuevo la reinicia.

    Se guarda `{wamid, body}` y no solo el texto: al crear el ticket hay que
    saber qué filas de `raw_messages` compusieron el bloque para vincularlas
    (CLAUDE.md, decisión #20)."""
    key = buffer_key(phone)
    await redis.rpush(key, BufferedMessage(wamid=wamid, body=message).model_dump_json())
    await redis.expire(key, ttl_seconds + _STORAGE_SAFETY_MARGIN_SECONDS)
    await redis.set(buffer_marker_key(phone), "1", ex=ttl_seconds)


def _parse_entry(raw: str) -> BufferedMessage:
    """Parseo defensivo por la transición: los bloques que ya estaban en
    Redis cuando se desplegó el cambio de formato traen el cuerpo del
    mensaje en texto plano, sin `wamid`. Duran lo que el TTL del buffer
    (menos de un minuto), pero perderlos sería perder un ticket."""
    try:
        return BufferedMessage(**json.loads(raw))
    except Exception:
        return BufferedMessage(wamid=None, body=raw)


async def spawn_watcher_if_needed(
    redis: Redis,
    phone: str,
    ttl_seconds: int,
    on_close: OnBufferClose,
    hold: HoldClose | None = None,
) -> None:
    """Asegura que exactamente un watcher esté corriendo para este teléfono.
    El lock es a nivel Redis (SET NX EX), no un dict en proceso — sigue
    siendo correcto si en el futuro corre más de una réplica del bot."""
    acquired = await redis.set(buffer_lock_key(phone), "1", nx=True, ex=ttl_seconds + 5)
    if not acquired:
        return
    task = asyncio.create_task(_watch(redis, phone, ttl_seconds, on_close, hold))
    track(task)


async def _watch(
    redis: Redis,
    phone: str,
    ttl_seconds: int,
    on_close: OnBufferClose,
    hold: HoldClose | None = None,
) -> None:
    key = buffer_key(phone)
    marker = buffer_marker_key(phone)
    try:
        wait_seconds: float = ttl_seconds
        holds = 0
        while True:
            await asyncio.sleep(wait_seconds)
            # PTTL (ms) en vez de TTL (s, redondeado al segundo más cercano)
            # — con TTL, el redondeo puede hacer que el watcher despierte
            # hasta un segundo tarde respecto al cierre real del debounce.
            remaining_ms = await redis.pttl(marker)
            if remaining_ms is not None and remaining_ms > 0:
                wait_seconds = remaining_ms / 1000
                continue
            # Con una sesión en curso, cerrar el bloque la pisaría: se
            # pospone volviendo a poner el marcador (y alargando los datos y
            # el candado), así que un mensaje nuevo sigue reiniciando la
            # ventana como siempre.
            if hold is not None and holds < MAX_HOLDS and await hold(phone):
                holds += 1
                hold_ms = int(HOLD_SECONDS * 1000)
                await redis.set(marker, "1", px=hold_ms)
                await redis.pexpire(key, hold_ms + _STORAGE_SAFETY_MARGIN_SECONDS * 1000)
                await redis.pexpire(buffer_lock_key(phone), hold_ms + 5000)
                wait_seconds = HOLD_SECONDS
                continue
            break

        # Leer y borrar en la misma operación: un mensaje que entrara en medio se
        # borraría sin haberse leído.
        async with redis.pipeline(transaction=True) as pipe:
            pipe.lrange(key, 0, -1)
            pipe.delete(key, marker)
            entries, _ = await pipe.execute()
        if entries:
            await on_close(phone, [_parse_entry(entry) for entry in entries])
    except Exception:
        logger.exception("Watcher de buffer falló para %s", phone)
    finally:
        await redis.delete(buffer_lock_key(phone))
        # `on_close` tarda (el modelo arma el título) y un mensaje que llegó
        # mientras tanto encontró el candado puesto: nadie lo está esperando.
        # `expire` dice si quedó algo y de paso le renueva el tiempo guardado.
        if await redis.expire(key, ttl_seconds + _STORAGE_SAFETY_MARGIN_SECONDS):
            await spawn_watcher_if_needed(redis, phone, ttl_seconds, on_close, hold)


async def recover_watchers(
    redis: Redis, ttl_seconds: int, on_close: OnBufferClose, hold: HoldClose | None = None
) -> int:
    """Al arrancar, re-levanta watchers para buffers que quedaron abiertos
    por un restart a medio conteo — si no, esos bloques nunca se cierran y
    el flujo se pierde en silencio."""
    recovered = 0
    async for key in redis.scan_iter(match=f"{KEY_PREFIX}buffer:*"):
        phone = phone_from_buffer_key(key)
        await spawn_watcher_if_needed(redis, phone, ttl_seconds, on_close, hold)
        recovered += 1
    return recovered
