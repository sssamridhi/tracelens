"""add trace context to events

Revision ID: b7c3e9a1f2d4
Revises: 45761422c305
Create Date: 2026-12-03 12:00:00.000000+00:00

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7c3e9a1f2d4"
down_revision: str | None = "45761422c305"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("events", sa.Column("trace_id", sa.String(length=32), nullable=True))
    op.add_column("events", sa.Column("span_id", sa.String(length=16), nullable=True))
    op.create_index(
        "ix_events_trace_id",
        "events",
        ["trace_id"],
        unique=False,
        postgresql_where=sa.text("trace_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_events_trace_id", table_name="events", postgresql_where=sa.text("trace_id IS NOT NULL")
    )
    op.drop_column("events", "span_id")
    op.drop_column("events", "trace_id")
