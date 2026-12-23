from __future__ import annotations

import re
from collections import Counter
from datetime import date, timedelta

import chess
import pytest
from sqlalchemy.orm import sessionmaker

from yura_chess.adapters.alice.models import TEXT_LIMIT, TTS_LIMIT
from yura_chess.application import puzzle_service
from yura_chess.domain.preferences import PauseStyle
from yura_chess.domain.puzzle import PuzzleAttempt, PuzzleAttemptStatus, daily_catalogue
from yura_chess.presentation.move_speech import (
    PAUSE_MARKUP,
    PIECE_NAMES,
    SoundEvent,
    SoundLibrary,
    add_move_sounds,
    add_pauses,
)
from yura_chess.voice.normalizer import normalize


def test_each_daily_position_is_fully_spoken_with_sound_and_extended_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    service = puzzle_service.PuzzleService(sessionmaker())
    sounds = SoundLibrary("alice-sounds-game-boot-1.opus", "", "", "", "")
    day = date(2027, 1, 1)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: day)
    heard_ids = set()
    for _ in range(1000):
        puzzle = puzzle_service._daily_puzzle(day)
        attempt = PuzzleAttempt(
            owner_key="p" * 64,
            puzzle_id=puzzle_service._daily_key(day),
            node=0,
            mistakes=0,
            hints=0,
            streak=0,
            status=PuzzleAttemptStatus.ACTIVE,
            revision=1,
        )
        opening = service.present(puzzle_service.OpenPuzzle(puzzle, attempt))
        paused = add_pauses(opening.speech, PauseStyle.EXTENDED)
        speech = add_move_sounds(paused, SoundEvent.START, None, None, True, sounds)
        spoken = speech.spoken()
        assert len(speech.text) <= TEXT_LIMIT and len(spoken) <= TTS_LIMIT, puzzle.id
        assert spoken.startswith("<speaker ") and PAUSE_MARKUP in spoken, puzzle.id
        board = chess.Board(puzzle.fen)
        board.push_uci(puzzle.moves[0])
        side = "белых" if board.turn == chess.WHITE else "черных"
        assert f"Ход {side}" in spoken, puzzle.id
        expected = Counter(
            ("белые" if piece.color else "черные", PIECE_NAMES[piece.piece_type], chess.square_name(sq))
            for sq, piece in board.piece_map().items()
        )
        heard = Counter()
        for colour, pieces in re.findall(r"(белые|черные) — ([^.;]+)", spoken):
            for piece in pieces.split(", "):
                name, square = piece.split(" ", 1)
                assert re.fullmatch(r"[а-яё]+ [а-яё]+", square), puzzle.id
                (token,) = normalize(square).signature
                heard[colour, name, token.value] += 1
        assert heard == expected, puzzle.id
        heard_ids.add(puzzle.id)
        day += timedelta(days=1)
    assert heard_ids == {puzzle.id for puzzle in daily_catalogue()}
