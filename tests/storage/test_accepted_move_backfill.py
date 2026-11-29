from __future__ import annotations

import json
from datetime import datetime, timedelta

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from yura_chess.domain.game import PlayerColor
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.models import GameMoveRow, UsageRequestRow
from yura_chess.storage.usage_repository import request_key


def test_backfill_requires_a_retained_replay_and_matching_player_move(database_engine: Engine) -> None:
    owner = "a" * 64
    first_at = datetime(2026, 11, 24, 12, 0)
    return_at = first_at + timedelta(days=1)
    moves = ("e2e4", "e7e5", "g1f3", "b8c6")
    with Session(database_engine) as session:
        repository = GameRepository(session)
        game = repository.create_game(owner, PlayerColor.WHITE)
        repository.append_moves(game.id, owner, game.revision, moves)
        for ply, moved_at in ((0, first_at), (2, return_at)):
            move = session.get(GameMoveRow, (game.id, ply))
            assert move is not None
            move.created_at = moved_at

        cases = (
            ("original", "move", first_at, 0, False),
            ("owed", "move", first_at, 0, True),
            ("return", "move", return_at - timedelta(seconds=1), 2, False),
            ("unconfirmed", "move", return_at + timedelta(hours=1), 2, False),
        )
        for session_id, message_id, requested_at, ply, owed in cases:
            replay, _ = repository.record_request("skill", session_id, message_id, "c" * 64, owner, game.id)
            replay.created_at = requested_at
            repository.store_response(
                replay,
                json.dumps(
                    {
                        "status": "ok",
                        "moves": moves[: ply + 2],
                        "player_move": moves[ply],
                        "engine_move": moves[ply + 1],
                        "settles_owed_reply": owed,
                    }
                ),
            )
        session.commit()

    config = Config("alembic.ini")
    config.set_main_option("script_location", "migrations")
    try:
        command.downgrade(config, "0022")
        command.upgrade(config, "head")
        with Session(database_engine) as session:
            actual = dict(session.execute(select(UsageRequestRow.request_key, UsageRequestRow.player_move_at)).all())
        assert actual == {
            request_key("skill", "original", "move"): first_at,
            request_key("skill", "owed", "move"): None,
            request_key("skill", "return", "move"): return_at,
            request_key("skill", "unconfirmed", "move"): None,
        }
    finally:
        command.upgrade(config, "head")
