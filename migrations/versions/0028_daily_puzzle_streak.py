"""Index daily puzzle streak comparisons."""

from collections.abc import Sequence

from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_puzzle_attempts_puzzle_status_streak", "puzzle_attempts", ["puzzle_id", "status", "streak"])


def downgrade() -> None:
    op.drop_index("ix_puzzle_attempts_puzzle_status_streak", table_name="puzzle_attempts")
