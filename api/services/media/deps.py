"""La bitácora `media_intakes` en la base (orden M1). Lo usa `MediaReceiver`,
que no conoce SQLAlchemy; las pruebas del receptor inyectan dobles."""

import uuid

from sqlalchemy import exists, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from database import AsyncSessionLocal
from models.orm import MediaIntake, RawMessage

from .receiver import MediaLog


async def media_already_handled(wamid: str) -> bool:
    async with AsyncSessionLocal() as db:
        found = await db.execute(
            select(
                exists().where(
                    MediaIntake.raw_message_id == RawMessage.id, RawMessage.wamid == wamid
                )
            )
        )
        return bool(found.scalar())


async def record_media_intake(log: MediaLog) -> uuid.UUID | None:
    """Inserta la fila del intento, ligada a su `raw_message`. Si ya había una (dos
    entregas a la vez), no hace nada y regresa `None`."""
    async with AsyncSessionLocal() as db:
        raw = (
            await db.execute(
                select(RawMessage.id, RawMessage.worker_id).where(RawMessage.wamid == log.wamid)
            )
        ).first()
        if raw is None:
            return None
        inserted = await db.execute(
            pg_insert(MediaIntake)
            .values(
                worker_id=raw.worker_id,
                raw_message_id=raw.id,
                media_id=log.media_id,
                mime_type=log.mime_type,
                sha256=log.sha256,
                size_bytes=log.size_bytes,
                status=log.status,
                error=log.error,
            )
            .on_conflict_do_nothing(index_elements=[MediaIntake.raw_message_id])
            .returning(MediaIntake.id)
        )
        new_id = inserted.scalar_one_or_none()
        await db.commit()
        return new_id


async def update_media_intake(log_id: uuid.UUID, **values) -> None:
    """Avanza el estatus de un intento (M2: `uploaded`, `submitted`, `failed`) y
    guarda lo que devolvió el sistema de tickets."""
    async with AsyncSessionLocal() as db:
        await db.execute(update(MediaIntake).where(MediaIntake.id == log_id).values(**values))
        await db.commit()
