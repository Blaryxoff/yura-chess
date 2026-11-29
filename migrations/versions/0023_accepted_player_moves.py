"""Track accepted player moves on their durable request events.

Revision ID: 0023
Revises: 0022
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("usage_requests", sa.Column("player_move_at", sa.DateTime(), nullable=True))
    op.execute(
        """
        UPDATE usage_requests AS r
        JOIN (
          SELECT MIN(SHA2(CONCAT(rr.skill_id, CHAR(0), rr.session_id, CHAR(0), rr.message_id), 256)) request_key,
                 MIN(rr.owner_key) owner_key, m.created_at
          FROM request_replays rr
          JOIN game_moves m ON m.game_id = rr.game_id AND m.actor = 'player'
            AND m.ply = JSON_LENGTH(rr.response_payload, '$.moves')
                - IF(JSON_TYPE(JSON_EXTRACT(rr.response_payload, '$.engine_move')) = 'STRING', 2, 1)
            AND m.uci = JSON_UNQUOTE(JSON_EXTRACT(rr.response_payload, '$.player_move'))
            AND m.created_at BETWEEN rr.created_at AND rr.created_at + INTERVAL 1 SECOND
          WHERE JSON_VALID(rr.response_payload)
            AND JSON_UNQUOTE(JSON_EXTRACT(rr.response_payload, '$.status')) IN ('ok', 'game_over', 'engine_unavailable')
            AND JSON_UNQUOTE(JSON_EXTRACT(rr.response_payload, '$.settles_owed_reply')) = 'false'
            AND NOT EXISTS (
              SELECT 1 FROM request_replays earlier
              WHERE earlier.game_id = rr.game_id AND earlier.session_id <> rr.session_id AND earlier.id < rr.id
                AND earlier.created_at BETWEEN m.created_at - INTERVAL 1 SECOND AND m.created_at
            )
          GROUP BY m.game_id, m.ply, m.created_at
          HAVING COUNT(*) = 1
        ) verified ON verified.request_key = r.request_key AND verified.owner_key = r.owner_key
        SET r.player_move_at = verified.created_at
        """
    )
    op.create_index(
        "ix_usage_requests_player_move_at", "usage_requests", ["player_move_at", "owner_key", "session_key"]
    )


def downgrade() -> None:
    op.drop_index("ix_usage_requests_player_move_at", table_name="usage_requests")
    op.drop_column("usage_requests", "player_move_at")
