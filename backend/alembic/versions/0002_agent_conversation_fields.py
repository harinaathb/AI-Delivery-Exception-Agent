"""agent conversation fields

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-24 10:00:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ACTIVE_SQL = (
    "('NEW', 'AWAITING_REPLY', 'COLLECTING', 'AWAITING_CONFIRMATION', "
    "'EXECUTING', 'REMINDER_SENT', 'HUMAN')"
)


def upgrade() -> None:
    op.add_column("conversations", sa.Column("tms_key_encrypted", sa.Text(), nullable=True))
    op.add_column("conversations", sa.Column("meta", sa.JSON(), nullable=True))
    op.create_index(
        "uq_conversations_active_shipment",
        "conversations",
        ["shipment_id"],
        unique=True,
        postgresql_where=sa.text(f"state IN {ACTIVE_SQL}"),
        sqlite_where=sa.text(f"state IN {ACTIVE_SQL}"),
    )


def downgrade() -> None:
    op.drop_index("uq_conversations_active_shipment", table_name="conversations")
    op.drop_column("conversations", "meta")
    op.drop_column("conversations", "tms_key_encrypted")
