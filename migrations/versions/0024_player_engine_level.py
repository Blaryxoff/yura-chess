"""Remember the engine level per player.

Revision ID: 0024
Revises: 0023
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("player_preferences", sa.Column("engine_skill_level", sa.SmallInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("player_preferences", "engine_skill_level")
