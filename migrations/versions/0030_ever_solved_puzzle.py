"""Remember solved puzzles when the current attempt is reset."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("puzzle_attempts", sa.Column("ever_solved", sa.Boolean(), nullable=False, server_default="0"))
    op.execute("UPDATE puzzle_attempts SET ever_solved = 1 WHERE status = 'solved'")


def downgrade() -> None:
    op.drop_column("puzzle_attempts", "ever_solved")
