"""media_intakes: bitácora de los comprobantes que llegan por WhatsApp

Orden M1 de `docs/PLAN-AUDITORIA-2026-11.md`. Una fila por mensaje de imagen o
documento, con el mismo criterio que `ticket_creations` (decisión #20): lo que
pasó con el archivo, incluidos los rechazos y las fallas, que de otro modo no
dejan rastro. El archivo no se guarda: va en memoria de Meta al sistema de
tickets (decisión I9 del plan).

`raw_message_id` es único: un reintento de Meta o el reproceso al arrancar
(orden B7) no vuelven a bajar el archivo.

Revision ID: a8c41e9d2b67
Revises: f3d9b2c7a481
Create Date: 2026-12-08

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a8c41e9d2b67'
down_revision: Union[str, Sequence[str], None] = 'f3d9b2c7a481'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "media_intakes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("worker_id", sa.UUID(), sa.ForeignKey("workers.id"), nullable=False),
        sa.Column("raw_message_id", sa.UUID(), sa.ForeignKey("raw_messages.id"), nullable=False),
        sa.Column("media_id", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=100), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("extraction", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("client_id", sa.UUID(), nullable=True),
        sa.Column("kind_hint", sa.String(length=20), nullable=True),
        sa.Column("external_intake_id", sa.UUID(), nullable=True),
        sa.Column("intake_number", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("raw_message_id"),
    )


def downgrade() -> None:
    op.drop_table("media_intakes")
