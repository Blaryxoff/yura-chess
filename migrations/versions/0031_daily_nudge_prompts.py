"""Track daily puzzle discovery nudges and per-user cooldown state.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("usage_users", sa.Column("daily_nudge_day", sa.Date(), nullable=True))
    op.add_column(
        "usage_users",
        sa.Column("daily_nudge_ignored_streak", sa.SmallInteger(), nullable=False, server_default="0"),
    )
    op.add_column("usage_requests", sa.Column("daily_prompt_kind", sa.String(24), nullable=True))


def downgrade() -> None:
    op.drop_column("usage_requests", "daily_prompt_kind")
    op.drop_column("usage_users", "daily_nudge_ignored_streak")
    op.drop_column("usage_users", "daily_nudge_day")
