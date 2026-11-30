from __future__ import annotations

from hashlib import sha256

import chess

from yura_chess.domain.analysis import PositionAnalysis, centipawn_loss
from yura_chess.domain.game import MAX_SKILL_LEVEL


def move_loss_budget(board: chess.Board, level: int) -> int | None:
    if level >= MAX_SKILL_LEVEL:
        return None
    level = max(0, level)
    max_loss_cp = 1000 * (MAX_SKILL_LEVEL - level) ** 2 // MAX_SKILL_LEVEL**2
    digest = sha256(board.fen().encode()).digest()
    roll = int.from_bytes(digest[:4], "big") / 2**32
    return int(max_loss_cp * (0.2 + 0.8 * roll))


def choose_move(analysis: PositionAnalysis, loss_budget: int) -> str | None:
    best = analysis.best
    if best is None:
        return None
    for candidate in reversed(analysis.candidates[1:]):
        if 0 < centipawn_loss(best.score, candidate.score) <= loss_budget:
            return candidate.move
    return best.move
