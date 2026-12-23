"""Keep the most recent training puzzle independent of daily attempts."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("puzzle_profiles", sa.Column("last_practice_id", sa.String(16), nullable=True))


def downgrade() -> None:
    op.drop_column("puzzle_profiles", "last_practice_id")
