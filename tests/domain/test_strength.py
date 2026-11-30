from __future__ import annotations

import chess

from yura_chess.domain.analysis import MoveCandidate, PositionAnalysis, Score
from yura_chess.domain.game import MAX_SKILL_LEVEL, PlayerColor
from yura_chess.domain.strength import choose_move, move_loss_budget


def test_levels_give_a_distinct_and_decreasing_loss_budget() -> None:
    board = chess.Board()
    budgets = [move_loss_budget(board, level) for level in range(MAX_SKILL_LEVEL)]

    assert budgets == sorted(set(budgets), reverse=True)
    assert budgets == [move_loss_budget(board.copy(), level) for level in range(MAX_SKILL_LEVEL)]
    assert move_loss_budget(board, -1) == move_loss_budget(board, 0)
    assert move_loss_budget(board, 20) is None
    assert move_loss_budget(board, 21) is None


def test_quiet_moves_are_weakened_only_by_a_scored_loss_within_budget() -> None:
    analysis = PositionAnalysis(
        fen=chess.STARTING_FEN,
        side_to_move=PlayerColor.WHITE,
        depth=5,
        candidates=(
            MoveCandidate("e2e4", Score(centipawns=40)),
            MoveCandidate("d2d4", Score(centipawns=40)),
            MoveCandidate("c2c4", Score(centipawns=25)),
            MoveCandidate("g1f3", Score(centipawns=-20)),
            MoveCandidate("a2a3", Score(centipawns=-230)),
        ),
    )

    assert choose_move(analysis, loss_budget=60) == "g1f3"
    assert choose_move(analysis, loss_budget=59) == "c2c4"
    assert choose_move(analysis, loss_budget=14) == "e2e4"


def test_winning_mate_can_be_delayed_within_budget() -> None:
    analysis = PositionAnalysis(
        fen="k7/8/1K6/8/8/8/8/7R w - - 0 1",
        side_to_move=PlayerColor.WHITE,
        depth=5,
        candidates=(
            MoveCandidate("h1h8", Score(mate_in=1)),
            MoveCandidate("h1g1", Score(mate_in=2)),
            MoveCandidate("h1h4", Score(centipawns=500)),
        ),
    )

    assert choose_move(analysis, loss_budget=1000) == "h1g1"
    assert choose_move(analysis, loss_budget=0) == "h1h8"


def test_previously_identical_levels_choose_different_moves_with_the_same_search() -> None:
    board = chess.Board()
    easier = move_loss_budget(board, 7)
    harder = move_loss_budget(board, 8)
    assert easier is not None and harder is not None
    analysis = PositionAnalysis(
        fen=board.fen(),
        side_to_move=PlayerColor.WHITE,
        depth=8,
        candidates=(
            MoveCandidate("e2e4", Score(centipawns=40)),
            MoveCandidate("a2a4", Score(centipawns=40 - easier)),
        ),
    )

    assert choose_move(analysis, easier) == "a2a4"
    assert choose_move(analysis, harder) == "e2e4"
