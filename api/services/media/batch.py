"""La tanda de comprobantes (orden M3): varios archivos seguidos, una pregunta.

Un trabajador reenvía tres fotos de golpe: se le pregunta cliente y tipo una vez,
y cada foto es su propio borrador. Es el mismo debounce que el buffer de texto
(`services/buffer/message_buffer.py`: marcador con TTL, un vigilante por teléfono
con candado en Redis, recuperación al arrancar), con sus propias llaves para que
una foto no se mezcle con un bloque de texto. Guarda lo que hace falta para crear
el borrador (`IntakeSubmitter.upload`), nunca el archivo: ese ya se subió.

- **Tope de 10 por tanda:** lo que pase de ahí se vuelve otra tanda al cerrar.
- **Con otra conversación en curso** (`hold`), el cierre se pospone cada 15 s hasta
  5 minutos; después cierra igual y quien la recibe decide (M3: crea los borradores
  sin preguntar, para no perder nada).
- **Con un archivo del mismo teléfono todavía subiéndose o leyéndose** (M4: la
  lectura tarda segundos), el cierre se pospone igual: tres fotos reenviadas
  juntas siguen siendo una sola pregunta aunque una tarde más en leerse.
- **La pista de cliente** (orden M6): lo que el trabajador escribe con la tanda
  abierta se guarda aquí (`push_hint`) y quien cierra la tanda lo usa para buscar
  el cliente. «Abierta» va desde que llega el mensaje del archivo (el contador de
  pendientes se sube antes de bajarlo) hasta que la pregunta ya salió (`closing`).
"""

import asyncio
import json
import logging
import math
from typing import Awaitable, Callable

from redis.asyncio import Redis

from services.buffer._tasks import track
from services.buffer.keys import (
    KEY_PREFIX,
    media_batch_closing_key,
    media_batch_hint_key,
    media_batch_key,
    media_batch_lock_key,
    media_batch_marker_key,
    media_batch_pending_key,
    phone_from_media_batch_hint_key,
    phone_from_media_batch_key,
)

logger = logging.getLogger(__name__)

BATCH_MAX = 10
HOLD_SECONDS = 15
MAX_HOLDS = 20  # 5 minutos
_STORAGE_SAFETY_MARGIN_SECONDS = 30
# Por si el proceso muere con un archivo a medias: el contador no se queda pegado.
PENDING_TTL_SECONDS = 120
# Lo que puede tardar en salir la pregunta (una búsqueda de cliente y el mensaje a
# Meta). Si el proceso muere a medias, la marca se va sola.
CLOSING_TTL_SECONDS = 30

OnBatchClose = Callable[[str, list[dict]], Awaitable[None]]
HoldClose = Callable[[str], Awaitable[bool]]


async def push_item(redis: Redis, phone: str, item: dict, ttl_seconds: int) -> None:
    """Agrega un archivo a la tanda en curso; cada archivo nuevo reinicia la espera."""
    key = media_batch_key(phone)
    await redis.rpush(key, json.dumps(item))
    await redis.expire(key, _keep_seconds(ttl_seconds))
    await redis.set(media_batch_marker_key(phone), "1", ex=ttl_seconds)


def _keep_seconds(ttl_seconds: int) -> int:
    """Lo que dura guardada una tanda (y su pista): su espera, más toda la espera
    por otra conversación, más el margen. Redis pide segundos enteros."""
    return ttl_seconds + _STORAGE_SAFETY_MARGIN_SECONDS + math.ceil(HOLD_SECONDS * MAX_HOLDS)


async def is_open(redis: Redis, phone: str) -> bool:
    """Hay un archivo en camino, una tanda esperando o una pregunta saliendo."""
    if await has_pending(redis, phone):
        return True
    return bool(
        await redis.exists(media_batch_key(phone), media_batch_closing_key(phone))
    )


async def push_hint(
    redis: Redis, phone: str, text: str, wamid: str | None, ttl_seconds: int
) -> None:
    """Guarda un texto como pista de cliente de la tanda abierta (orden M6)."""
    key = media_batch_hint_key(phone)
    await redis.rpush(key, json.dumps({"text": text, "wamid": wamid}))
    await redis.expire(key, _keep_seconds(ttl_seconds))


async def pop_hints(redis: Redis, phone: str) -> list[dict]:
    """Saca las pistas en el orden en que llegaron; las borra en la misma operación."""
    key = media_batch_hint_key(phone)
    async with redis.pipeline(transaction=True) as pipe:
        pipe.lrange(key, 0, -1)
        pipe.delete(key)
        raw, _ = await pipe.execute()
    hints = []
    for entry in raw:
        try:
            hint = json.loads(entry)
        except Exception:
            logger.warning("Pista de cliente ilegible; se descarta")
            continue
        if isinstance(hint, dict) and (hint.get("text") or "").strip():
            hints.append(hint)
    return hints


async def phones_with_hints(redis: Redis) -> list[str]:
    """Para el arranque: los teléfonos con pistas guardadas."""
    return [
        phone_from_media_batch_hint_key(key)
        async for key in redis.scan_iter(match=f"{KEY_PREFIX}hint:media_batch:*")
    ]


async def mark_pending(redis: Redis, phone: str) -> None:
    """Un archivo empezó a subirse y leerse: la tanda no cierra hasta que entre."""
    key = media_batch_pending_key(phone)
    await redis.incr(key)
    await redis.expire(key, PENDING_TTL_SECONDS)


# En un solo paso: con `DECR` y luego `DEL`, otro archivo que se marcara en medio
# perdía su marca, y la tanda cerraba sin esperarlo.
_UNMARK_PENDING = "if redis.call('DECR', KEYS[1]) <= 0 then redis.call('DEL', KEYS[1]) end"


async def unmark_pending(redis: Redis, phone: str) -> None:
    await redis.eval(_UNMARK_PENDING, 1, media_batch_pending_key(phone))


async def has_pending(redis: Redis, phone: str) -> bool:
    value = await redis.get(media_batch_pending_key(phone))
    return value is not None and int(value) > 0


async def spawn_watcher_if_needed(
    redis: Redis, phone: str, ttl_seconds: int, on_close: OnBatchClose, hold: HoldClose
) -> None:
    acquired = await redis.set(media_batch_lock_key(phone), "1", nx=True, ex=ttl_seconds + 5)
    if not acquired:
        return
    track(asyncio.create_task(_watch(redis, phone, ttl_seconds, on_close, hold)))


async def _watch(
    redis: Redis, phone: str, ttl_seconds: int, on_close: OnBatchClose, hold: HoldClose
) -> None:
    key = media_batch_key(phone)
    marker = media_batch_marker_key(phone)
    lock = media_batch_lock_key(phone)
    try:
        wait: float = ttl_seconds
        holds = 0
        while True:
            await asyncio.sleep(wait)
            remaining_ms = await redis.pttl(marker)
            if remaining_ms is not None and remaining_ms > 0:
                wait = remaining_ms / 1000
                await redis.expire(lock, int(wait) + 5)
                continue
            if holds < MAX_HOLDS and (await has_pending(redis, phone) or await hold(phone)):
                holds += 1
                hold_ms = int(HOLD_SECONDS * 1000)
                await redis.set(marker, "1", px=hold_ms)
                await redis.pexpire(lock, hold_ms + 5000)
                wait = HOLD_SECONDS
                continue
            break

        # Leer y borrar en la misma operación: un archivo que entrara en medio se
        # borraría sin haberse leído.
        async with redis.pipeline(transaction=True) as pipe:
            pipe.lrange(key, 0, -1)
            pipe.delete(key, marker)
            raw, _ = await pipe.execute()
        items = [_parse(entry) for entry in raw]
        items = [item for item in items if item is not None]
        batch, rest = items[:BATCH_MAX], items[BATCH_MAX:]
        if rest:
            # Lo que pasó del tope es otra tanda, con su propia pregunta.
            for item in rest:
                await push_item(redis, phone, item, ttl_seconds)
        if batch:
            # Mientras sale la pregunta, la tanda ya no está en Redis pero sigue
            # «abierta»: un texto que llega ahora es la respuesta, no un ticket.
            closing = media_batch_closing_key(phone)
            await redis.set(closing, "1", ex=CLOSING_TTL_SECONDS)
            try:
                await on_close(phone, batch)
            finally:
                await redis.delete(closing)
    except Exception:
        logger.exception("Vigilante de la tanda de comprobantes falló para %s", phone)
    finally:
        await redis.delete(lock)
        if await redis.exists(key):
            await spawn_watcher_if_needed(redis, phone, ttl_seconds, on_close, hold)


def _parse(raw: str) -> dict | None:
    try:
        item = json.loads(raw)
    except Exception:
        logger.warning("Archivo de la tanda ilegible; se descarta")
        return None
    return item if isinstance(item, dict) and item.get("wamid") else None


async def recover_watchers(
    redis: Redis, ttl_seconds: int, on_close: OnBatchClose, hold: HoldClose
) -> int:
    """Al arrancar, re-levanta los vigilantes de las tandas que quedaron abiertas."""
    recovered = 0
    async for key in redis.scan_iter(match=f"{KEY_PREFIX}media_batch:*"):
        await spawn_watcher_if_needed(
            redis, phone_from_media_batch_key(key), ttl_seconds, on_close, hold
        )
        recovered += 1
    return recovered
