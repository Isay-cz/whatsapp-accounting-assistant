"""raw_messages.processed_at; ticket_creations.created_at NOT NULL

Orden B7 de `docs/PLAN-AUDITORIA-2026-11.md`. El webhook marcaba el mensaje
como visto (commit de `raw_messages`) **antes** de procesarlo: si el proceso
caía entre el commit y la tarea en segundo plano, el reintento de Meta se
descartaba como duplicado y el mensaje nunca entraba al buffer. Ahora
`processed_at` se llena al terminar el procesamiento, y al arrancar se
reprocesan las filas de la última hora que se quedaron sin él.

Las filas que ya existían se dan por procesadas (`processed_at = received_at`):
sin eso, el primer arranque tras desplegar reprocesaría los mensajes de la
última hora y los metería otra vez al buffer.

De paso se cierra la diferencia que enseñaba `alembic check`:
`ticket_creations.created_at` es `NOT NULL` en el modelo y la migración
`c2f81a4d6e70` la creó admitiendo nulos. Nunca hay nulos (tiene default); el
`UPDATE` previo es solo por si acaso.

Revision ID: f3d9b2c7a481
Revises: e7a92c5f18bd
Create Date: 2026-12-08

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = 'f3d9b2c7a481'
down_revision: Union[str, Sequence[str], None] = 'e7a92c5f18bd'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "raw_messages",
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("UPDATE raw_messages SET processed_at = received_at")

    op.execute("UPDATE ticket_creations SET created_at = now() WHERE created_at IS NULL")
    op.alter_column(
        "ticket_creations",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        existing_server_default=sa.text("now()"),
        nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "ticket_creations",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        existing_server_default=sa.text("now()"),
        nullable=True,
    )
    op.drop_column("raw_messages", "processed_at")
