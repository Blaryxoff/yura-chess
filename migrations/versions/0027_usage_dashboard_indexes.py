"""Add indexes used by dashboard time-window queries.

Revision ID: 0027
Revises: 0026
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_game_moves_created_actor_game",
        "game_moves",
        ["created_at", "actor", "game_id"],
    )
    op.create_index(
        "ix_games_last_player_move_owner",
        "games",
        ["last_player_move_at", "owner_key"],
    )


def downgrade() -> None:
    op.drop_index("ix_game_moves_created_actor_game", table_name="game_moves")
    op.drop_index("ix_games_last_player_move_owner", table_name="games")
