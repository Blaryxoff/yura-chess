from __future__ import annotations

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean
from time import perf_counter

import chess
import chess.engine

from yura_chess.domain.game import MAX_SKILL_LEVEL
from yura_chess.engine.stockfish import StockfishProcess

_OPENINGS = (
    "",
    "e4 e5 Nf3",
    "e4 c5 Nf3 d6",
    "d4 Nf6 c4 g6",
    "d4 d5 c4 e6",
    "c4 e5 Nc3 Nf6",
    "e4 c6 d4 d5 Nc3",
    "e4 e6 d4 d5 e5",
)
_LEVELS = range(MAX_SKILL_LEVEL + 1)
_BASELINE_LEVELS = (0, 5, 10)
_PUZZLES = Path(__file__).resolve().parents[1] / "src/yura_chess/data/puzzles.jsonl"


def _positions() -> dict[str, list[chess.Board]]:
    groups: dict[str, list[chess.Board]] = {"opening": [], "middlegame": [], "endgame": []}
    for opening in _OPENINGS:
        board = chess.Board()
        for san in opening.split():
            board.push_san(san)
        groups["opening"].append(board.copy(stack=False))

    puzzles = [json.loads(line) for line in _PUZZLES.read_text().splitlines()]
    random.Random(42).shuffle(puzzles)
    for stage in ("middlegame", "endgame"):
        for puzzle in puzzles:
            if stage not in puzzle["themes"] or not 900 <= puzzle["rating"] <= 1700:
                continue
            board = chess.Board(puzzle["fen"])
            if board.is_valid() and not board.is_game_over() and board.legal_moves.count() >= 4:
                groups[stage].append(board)
            if len(groups[stage]) == len(_OPENINGS):
                break
    return groups


def _scores(judge: chess.engine.SimpleEngine, board: chess.Board, replies: set[chess.Move]) -> dict[chess.Move, int]:
    reference = judge.analyse(board, chess.engine.Limit(depth=12), game=object())["pv"][0]
    roots = sorted(replies | {reference}, key=lambda move: move.uci())
    lines = judge.analyse(board, chess.engine.Limit(depth=11), multipv=len(roots), root_moves=roots, game=object())
    return {line["pv"][0]: line["score"].pov(board.turn).score(mate_score=10_000) for line in lines}


def _measure(engine_path: str, judge_path: str, positions: list[chess.Board]) -> tuple[dict[str, float], float]:
    process = StockfishProcess(engine_path, threads=1, hash_mb=64, skill_level=5)
    losses: dict[str, list[int]] = {}
    max_seconds = 0.0
    try:
        with (
            chess.engine.SimpleEngine.popen_uci(judge_path) as judge,
            chess.engine.SimpleEngine.popen_uci(engine_path) as baseline,
        ):
            judge.configure({"Threads": 1, "Hash": 64})
            baseline.configure({"Threads": 1, "Hash": 64})
            for board in positions:
                replies = {}
                for level in _LEVELS:
                    start = perf_counter()
                    replies[str(level)] = chess.Move.from_uci(process.best_move(board, 1.0, level=level))
                    max_seconds = max(max_seconds, perf_counter() - start)
                for level in _BASELINE_LEVELS:
                    move = baseline.play(board, chess.engine.Limit(time=1.0), options={"Skill Level": level}).move
                    if move is None:
                        raise RuntimeError("baseline returned no move")
                    replies[f"old {level}"] = move
                if any(move not in board.legal_moves for move in replies.values()):
                    raise RuntimeError(f"illegal reply to {board.fen()}")
                scores = _scores(judge, board, set(replies.values()))
                best_score = max(scores.values())
                for label, move in replies.items():
                    losses.setdefault(label, []).append(min(1000, best_score - scores[move]))
    finally:
        process.close()
    return {level: mean(values) for level, values in losses.items()}, max_seconds


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare spoken levels against the old direct Stockfish levels.")
    parser.add_argument("engine", help="Stockfish binary used to play the positions")
    parser.add_argument("--judge", help="Stockfish binary used to compare moves, defaults to the playing binary")
    args = parser.parse_args()

    print("Mean centipawn loss (each position capped at 1000). Higher means weaker play.")
    positions = _positions()
    with ThreadPoolExecutor(max_workers=len(positions)) as executor:
        runs = {
            stage: executor.submit(_measure, args.engine, args.judge or args.engine, boards)
            for stage, boards in positions.items()
        }
        results = {stage: run.result() for stage, run in runs.items()}
    print(f"{'Level':>6} {'Opening':>9} {'Middlegame':>12} {'Endgame':>9}")
    for level in (*map(str, _LEVELS), *(f"old {level}" for level in _BASELINE_LEVELS)):
        losses = [stage_losses[level] for stage_losses, _ in results.values()]
        print(f"{level:>6} {losses[0]:9.0f} {losses[1]:12.0f} {losses[2]:9.0f}")
    print(f"Longest move: {max(seconds for _, seconds in results.values()):.3f}s")


if __name__ == "__main__":
    main()
