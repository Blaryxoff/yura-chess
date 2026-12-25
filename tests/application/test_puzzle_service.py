"""Voice puzzles — always against a real MariaDB, and never against a game."""

from __future__ import annotations

import random
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from threading import Barrier

import chess
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.application import puzzle_service
from yura_chess.application.command_router import CommandKind, PuzzleQuestion, PuzzleRequest, route
from yura_chess.application.conversation import ConversationService
from yura_chess.application.game_service import RequestContext
from yura_chess.application.puzzle_service import OpenPuzzle, PuzzleService
from yura_chess.domain.analysis import PositionAnalysis
from yura_chess.domain.game import PlayerColor
from yura_chess.domain.puzzle import Puzzle, PuzzleAttemptStatus, PuzzleBucket, PuzzleProfile, catalogue
from yura_chess.presentation.help_speech import HelpState, HelpTopic
from yura_chess.presentation.move_speech import SoundEvent, spell_square
from yura_chess.settings import Settings
from yura_chess.storage.database import session_scope
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.models import PUZZLE_ID_LENGTH, PuzzleAttemptRow, UsagePuzzlePlayRow, UsageUserRow
from yura_chess.storage.puzzle_repository import PuzzleRepository

pytestmark = pytest.mark.anyio

OWNER = "p" * 64

# Shipped catalogue entries the tests drive end to end.
MATE_IN_ONE = "001cr"
MATE_IN_TWO = "000hf"
LONG_LINE = "00008"


class FakeEngine:
    """Plays the first legal move; a puzzle never asks it for anything else."""

    async def best_move(
        self,
        board: chess.Board,
        search_time: float | None = None,
        skill_level: int | None = None,
    ) -> str:
        return next(iter(board.legal_moves)).uci()

    async def analyse(
        self,
        board: chess.Board,
        search_time: float | None = None,
        candidates: int | None = None,
    ) -> PositionAnalysis:
        return PositionAnalysis(
            fen=board.fen(),
            side_to_move=PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK,
            depth=1,
            candidates=(),
        )


class FixedChoice(random.Random):
    """Picks the puzzle the test named, so selection is not a coin toss."""

    def __init__(self, *puzzle_ids: str) -> None:
        super().__init__(0)
        self._wanted = list(puzzle_ids)

    def choice(self, seq):  # type: ignore[override] # noqa: ANN001, ANN201 - Sequence[Puzzle]
        wanted = self._wanted.pop(0) if self._wanted else None
        if wanted is None:
            return seq[0]
        return next((entry for entry in seq if entry.id == wanted), puzzle(wanted))


def context(message_id: int, *, new: bool = False) -> RequestContext:
    value = f"p{message_id}"
    return RequestContext("shell", "puzzles", value, value.ljust(64, "0"), new)


def puzzle(puzzle_id: str) -> Puzzle:
    return next(entry for entry in catalogue() if entry.id == puzzle_id)


def service(session_factory: sessionmaker[Session], *puzzle_ids: str) -> PuzzleService:
    return PuzzleService(session_factory, FixedChoice(*puzzle_ids))


def open_puzzle(service: PuzzleService, owner_key: str = OWNER) -> OpenPuzzle:
    found = service.find_open(owner_key)
    assert found is not None
    return found


def attempt(session_factory: sessionmaker[Session], puzzle_id: str):  # noqa: ANN201 - PuzzleAttempt | None
    with session_scope(session_factory) as session:
        return PuzzleRepository(session).find_attempt(OWNER, puzzle_id)


def profile(session_factory: sessionmaker[Session]) -> PuzzleProfile:
    with session_scope(session_factory) as session:
        return PuzzleRepository(session).load_profile(OWNER)


def store_profile(session_factory: sessionmaker[Session], stored: PuzzleProfile) -> None:
    with session_scope(session_factory) as session:
        PuzzleRepository(session).save_profile(stored)


def start(service: PuzzleService, message_id: int, theme: str | None = None) -> None:
    reply = service.answer(OWNER, PuzzleRequest(PuzzleQuestion.START, theme=theme), context(message_id), None)
    assert reply.sound is SoundEvent.START


def test_a_mate_in_one_is_solved_by_the_single_recorded_move(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    start(puzzles, 1)

    reply = puzzles.play(OWNER, open_puzzle(puzzles), "d7e8", context(2))

    assert "решена" in reply.speech.text
    assert reply.active is False
    assert reply.sound is SoundEvent.SUCCESS
    assert attempt(session_factory, MATE_IN_ONE).status is PuzzleAttemptStatus.SOLVED
    assert profile(session_factory).clean_streak == 1


def test_a_mate_in_two_is_solved_through_its_forced_reply(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)

    first = puzzles.play(OWNER, open_puzzle(puzzles), "e2e6", context(2))

    assert "Я отвечаю" in first.speech.text
    assert first.active is True
    # `e2e6` checks and the forced `f7f8` parries it, but the answer named both.
    assert "Шах" in first.speech.text
    assert first.sound is SoundEvent.CHECK
    # The forced reply is applied with the move it answers: the player is asked
    # for the next move of the line, not for the same one again.
    assert attempt(session_factory, MATE_IN_TWO).node == 3

    second = puzzles.play(OWNER, open_puzzle(puzzles), "e6f7", context(3))

    assert "решена" in second.speech.text
    assert second.sound is SoundEvent.SUCCESS
    assert attempt(session_factory, MATE_IN_TWO).status is PuzzleAttemptStatus.SOLVED


def test_a_long_line_asks_for_every_player_move_in_turn(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, LONG_LINE)
    start(puzzles, 1)
    entry = puzzle(LONG_LINE)

    nodes = []
    for step, index in enumerate((1, 3, 5), start=2):
        current = open_puzzle(puzzles)
        assert current.expected == entry.moves[index]
        puzzles.play(OWNER, current, entry.moves[index], context(step))
        nodes.append(attempt(session_factory, LONG_LINE).node)

    assert nodes == [3, 5, 5]
    assert attempt(session_factory, LONG_LINE).status is PuzzleAttemptStatus.SOLVED


def test_a_different_mate_solves_a_mate_puzzle(session_factory: sessionmaker[Session]) -> None:
    """The source line records one mate; another one is just as good a solution."""
    puzzles = service(session_factory)
    synthetic = Puzzle(
        id="synthetic-mate",
        fen="6k1/1p3ppp/8/8/8/8/8/R3R1K1 b - - 0 1",
        moves=("b7b6", "a1a8"),
        rating=800,
        themes=("mateIn1",),
        bucket=PuzzleBucket.LOW,
    )
    with session_scope(session_factory) as session:
        started = PuzzleRepository(session).start_attempt(OWNER, synthetic.id)

    reply = puzzles.play(OWNER, OpenPuzzle(synthetic, started), "e1e8", context(1))

    assert "решена" in reply.speech.text
    assert attempt(session_factory, synthetic.id).status is PuzzleAttemptStatus.SOLVED


def test_a_legal_wrong_move_is_counted_once_and_never_played(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)

    reply = puzzles.play(OWNER, open_puzzle(puzzles), "b3b4", context(2))

    assert "не решает" in reply.speech.text
    assert "покажи решение" not in reply.speech.text
    assert reply.active is True
    stored = attempt(session_factory, MATE_IN_TWO)
    assert (stored.node, stored.mistakes, stored.status) == (0, 1, PuzzleAttemptStatus.ACTIVE)


def test_a_replayed_wrong_move_counts_no_second_mistake(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)
    puzzles.play(OWNER, open_puzzle(puzzles), "b3b4", context(2))
    before = attempt(session_factory, MATE_IN_TWO)

    puzzles.play(OWNER, open_puzzle(puzzles), "b3b4", context(2))

    after = attempt(session_factory, MATE_IN_TWO)
    assert (after.mistakes, after.revision) == (before.mistakes, before.revision)


def test_a_replayed_correct_move_does_not_advance_the_line_twice(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)
    first = open_puzzle(puzzles)
    puzzles.play(OWNER, first, "e2e6", context(2))
    before = attempt(session_factory, MATE_IN_TWO)

    # The same delivery, judged against the position it created: without the
    # replay claim it would be read as a wrong move.
    replayed = puzzles.play(OWNER, open_puzzle(puzzles), "e2e6", context(2))

    after = attempt(session_factory, MATE_IN_TWO)
    assert (after.node, after.mistakes, after.revision) == (before.node, before.mistakes, before.revision)
    assert "не решает" not in replayed.speech.text


def test_puzzle_play_counts_first_answer_once_per_run_including_repeats(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO, MATE_IN_TWO)

    def play_count() -> int:
        with session_scope(session_factory) as session:
            return len(session.scalars(select(UsagePuzzlePlayRow)).all())

    start(puzzles, 1)
    assert play_count() == 0
    puzzles.hint(OWNER, open_puzzle(puzzles), context(2))
    assert play_count() == 0

    puzzles.play(OWNER, open_puzzle(puzzles), "b3b4", context(3))
    puzzles.play(OWNER, open_puzzle(puzzles), "b3b4", context(3))
    puzzles.play(OWNER, open_puzzle(puzzles), "e2e6", context(4))
    puzzles.play(OWNER, open_puzzle(puzzles), "e6f7", context(5))
    assert play_count() == 1

    start(puzzles, 6)
    assert play_count() == 1
    puzzles.play(OWNER, open_puzzle(puzzles), "e2e6", context(7))
    assert play_count() == 2


def test_hints_escalate_once_per_request(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)

    texts = [puzzles.hint(OWNER, open_puzzle(puzzles), context(step)).speech.text for step in range(2, 6)]
    replayed = puzzles.hint(OWNER, open_puzzle(puzzles), context(5))

    assert "шаха" in texts[0]
    assert "ферзь" in texts[1]
    assert "e6" in texts[2]
    assert "Полная подсказка" in texts[3]
    # The fifth delivery is the fourth request again: it neither escalates nor
    # counts a fifth hint.
    assert replayed.speech.text == texts[3]
    assert attempt(session_factory, MATE_IN_TWO).hints == 4


def test_the_solution_is_read_out_and_closes_the_attempt(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)

    reply = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(2), open_puzzle(puzzles))

    assert reply.speech.text.startswith("Решение:")
    assert reply.active is False
    assert attempt(session_factory, MATE_IN_TWO).status is PuzzleAttemptStatus.FAILED


def test_a_replayed_solution_repeats_the_solution_text(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)
    request = context(2)
    first = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), request, open_puzzle(puzzles))

    replayed = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), request, None)

    assert replayed == first


def test_a_replayed_final_move_repeats_the_solved_answer(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    start(puzzles, 1)
    current = open_puzzle(puzzles)
    request = context(2)
    first = puzzles.play(OWNER, current, "d7e8", request)

    replayed = puzzles.play(OWNER, current, "d7e8", request)

    assert replayed == first


def test_three_clean_solves_raise_the_difficulty_by_one_step(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE, MATE_IN_ONE, MATE_IN_ONE)

    for step in range(3):
        start(puzzles, step * 2 + 1)
        solved = puzzles.play(OWNER, open_puzzle(puzzles), "d7e8", context(step * 2 + 2))
        assert "сери" not in solved.speech.text.lower()
        assert "Задача решена" in solved.speech.text
        if step < 2:
            assert profile(session_factory).bucket is PuzzleBucket.MEDIUM

    assert profile(session_factory).bucket is PuzzleBucket.HIGH
    assert profile(session_factory).clean_streak == 3


def test_a_solve_with_a_hint_does_not_count_towards_the_clean_streak(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    start(puzzles, 1)
    puzzles.hint(OWNER, open_puzzle(puzzles), context(2))

    puzzles.play(OWNER, open_puzzle(puzzles), "d7e8", context(3))

    stored = profile(session_factory)
    assert (stored.clean_streak, stored.bucket) == (0, PuzzleBucket.MEDIUM)


def test_two_failures_lower_the_difficulty_by_one_step(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory, MATE_IN_TWO, MATE_IN_ONE)

    start(puzzles, 1)
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(2), open_puzzle(puzzles))
    assert profile(session_factory).bucket is PuzzleBucket.MEDIUM

    start(puzzles, 3)
    # Leaving after a wrong move is the second failure, even without a solution.
    puzzles.play(OWNER, open_puzzle(puzzles), "b2b3", context(4))
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.EXIT), context(5), open_puzzle(puzzles))

    stored = profile(session_factory)
    assert (stored.bucket, stored.failure_streak) == (PuzzleBucket.LOW, 2)


def test_a_solve_between_two_failures_keeps_the_difficulty(session_factory: sessionmaker[Session]) -> None:
    """Demotion follows two failures in a row, and a solve breaks the row."""
    puzzles = service(session_factory, MATE_IN_TWO, MATE_IN_ONE, LONG_LINE)

    start(puzzles, 1)
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(2), open_puzzle(puzzles))

    start(puzzles, 3)
    puzzles.hint(OWNER, open_puzzle(puzzles), context(4))
    puzzles.play(OWNER, open_puzzle(puzzles), "d7e8", context(5))
    assert profile(session_factory).failure_streak == 0

    start(puzzles, 6)
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(7), open_puzzle(puzzles))

    stored = profile(session_factory)
    assert (stored.bucket, stored.failure_streak) == (PuzzleBucket.MEDIUM, 1)


def test_leaving_a_clean_attempt_changes_no_difficulty(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)

    reply = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.EXIT), context(2), open_puzzle(puzzles))

    assert reply.active is False
    assert attempt(session_factory, MATE_IN_TWO).status is PuzzleAttemptStatus.ABANDONED
    stored = profile(session_factory)
    assert (stored.bucket, stored.failure_streak, stored.clean_streak) == (PuzzleBucket.MEDIUM, 0, 0)


def test_the_difficulty_never_leaves_the_shipped_bands(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory)

    for step in range(4):
        start(puzzles, step * 2 + 1)
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(step * 2 + 2), open_puzzle(puzzles))

    assert profile(session_factory).bucket is PuzzleBucket.LOW


def test_a_theme_request_picks_a_puzzle_of_that_theme(session_factory: sessionmaker[Session]) -> None:
    puzzles = PuzzleService(session_factory, random.Random(7))
    store_profile(session_factory, PuzzleProfile(OWNER, bucket=PuzzleBucket.HIGH))

    start(puzzles, 1, theme="mateIn1")

    assert "mateIn1" in open_puzzle(puzzles).puzzle.themes


def test_a_plain_request_picks_a_puzzle_of_the_stored_difficulty(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = PuzzleService(session_factory, random.Random(11))
    store_profile(session_factory, PuzzleProfile(OWNER, bucket=PuzzleBucket.HIGH))

    start(puzzles, 1)

    assert open_puzzle(puzzles).puzzle.bucket is PuzzleBucket.HIGH


def test_the_next_puzzle_is_a_different_one(session_factory: sessionmaker[Session]) -> None:
    puzzles = PuzzleService(session_factory, random.Random(3))
    start(puzzles, 1)
    first = open_puzzle(puzzles).puzzle.id

    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.NEXT), context(2), open_puzzle(puzzles))

    assert open_puzzle(puzzles).puzzle.id != first


def test_skipping_after_a_wrong_move_does_not_count_as_a_failure(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO, MATE_IN_ONE)
    start(puzzles, 1)
    puzzles.play(OWNER, open_puzzle(puzzles), "b3b4", context(2))

    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.NEXT), context(3), open_puzzle(puzzles))

    skipped = attempt(session_factory, MATE_IN_TWO)
    assert skipped.status is PuzzleAttemptStatus.ABANDONED
    assert profile(session_factory).failure_streak == 0


def test_a_failed_selection_rolls_back_its_replay_claim(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    original = PuzzleRepository.start_attempt

    def fail_once(repository: PuzzleRepository, owner_key: str, puzzle_id: str):  # noqa: ANN202
        monkeypatch.setattr(PuzzleRepository, "start_attempt", original)
        raise RuntimeError("selection failed")

    monkeypatch.setattr(PuzzleRepository, "start_attempt", fail_once)
    request = context(1)

    with pytest.raises(RuntimeError, match="selection failed"):
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.START), request, None)

    replayed = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.START), request, None)
    assert "Задача" in replayed.speech.text
    assert puzzles.find_open(OWNER) is not None


def test_a_first_puzzle_profile_deadlock_retries_the_whole_claim(
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    original = PuzzleRepository.start_attempt
    attempts = 0

    def deadlock_once(repository: PuzzleRepository, owner_key: str, puzzle_id: str):  # noqa: ANN202
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OperationalError("INSERT", {}, Exception(1213, "deadlock"))
        return original(repository, owner_key, puzzle_id)

    monkeypatch.setattr(PuzzleRepository, "start_attempt", deadlock_once)
    request = context(1)

    first = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.START), request, None)
    replayed = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.START), request, None)

    assert attempts == 2
    assert replayed == first
    assert puzzles.find_open(OWNER) is not None


def test_the_series_is_reported_without_touching_the_attempt(
    session_factory: sessionmaker[Session],
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    start(puzzles, 1)
    before = attempt(session_factory, MATE_IN_ONE)

    reply = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.STREAK), context(2), open_puzzle(puzzles))

    assert reply.speech.text == "Серии пока нет. Впереди никого."
    assert reply.active is True
    assert attempt(session_factory, MATE_IN_ONE).revision == before.revision


def test_repeating_a_puzzle_is_read_only(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    start(puzzles, 1)
    before = attempt(session_factory, MATE_IN_TWO)

    repeated = puzzles.answer(
        OWNER,
        PuzzleRequest(PuzzleQuestion.REPEAT),
        context(2),
        open_puzzle(puzzles),
    )

    assert repeated.speech.text.startswith("Повторяю. Задача")
    assert attempt(session_factory, MATE_IN_TWO).revision == before.revision


@pytest.mark.parametrize(
    "utterance",
    [
        "какая сейчас задача",
        "напомни условие",
        "какие задачи сейчас открыты",
        "какая задача",
        "что за задача",
        "повтори задание",
    ],
)
async def test_current_puzzle_questions_repeat_it_without_changing_the_attempt(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    utterance: str,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "дай задачу", context(1, new=True))
    before = attempt(session_factory, MATE_IN_TWO)

    reply = await conversation.handle(OWNER, utterance, context(2), opened.state)

    assert reply.speech.text.startswith("Повторяю. Задача")
    assert attempt(session_factory, MATE_IN_TWO) == before


async def test_a_current_puzzle_question_without_one_explains_how_to_start(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)

    reply = await conversation.handle(OWNER, "какая сейчас задача", context(1))

    assert reply.speech.text == "Сейчас нет задачи. Скажите «решить задачу»."
    assert puzzles.find_open(OWNER) is None


@pytest.mark.parametrize("utterance", ["какие задачи я решал", "история моих задач"])
async def test_history_questions_give_an_honest_read_only_answer(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    utterance: str,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "дай задачу", context(1, new=True))
    before = attempt(session_factory, MATE_IN_TWO)

    reply = await conversation.handle(OWNER, utterance, context(2), opened.state)

    assert "Списка" in reply.speech.text
    assert "Вы пока не решили ни одной задачи." in reply.speech.text
    assert attempt(session_factory, MATE_IN_TWO) == before


async def test_catalogue_help_during_a_puzzle_does_not_change_the_attempt(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "дай задачу", context(1, new=True))
    before = attempt(session_factory, MATE_IN_TWO)

    reply = await conversation.handle(OWNER, "на какие темы есть задачи", context(2), opened.state)

    assert reply.state.help == HelpState(topic=HelpTopic.PUZZLES, page=0)
    assert "Темы:" in reply.speech.text
    assert attempt(session_factory, MATE_IN_TWO) == before


def test_puzzles_are_isolated_between_owners(session_factory: sessionmaker[Session]) -> None:
    other = "q" * 64
    puzzles = service(session_factory, MATE_IN_ONE)
    start(puzzles, 1)

    assert puzzles.find_open(other) is None


async def test_a_puzzle_move_never_touches_the_game(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    started = await conversation.handle(OWNER, "", context(1))
    game_id = started.state.game_id or ""
    with session_scope(session_factory) as session:
        before = GameRepository(session).load(game_id, OWNER)

    await conversation.handle(OWNER, "дай задачу", context(2), started.state)
    wrong = await conversation.handle(OWNER, "пешка бэ четыре", context(3), started.state)

    with session_scope(session_factory) as session:
        after = GameRepository(session).load(game_id, OWNER)
    assert "не решает" in wrong.speech.text
    assert (after.moves, after.revision, after.pending_engine_turn) == (
        before.moves,
        before.revision,
        before.pending_engine_turn,
    )


async def test_conversation_replays_a_terminal_puzzle_move_exactly(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "дай задачу", context(1, new=True))
    request = context(2)

    first = await conversation.handle(OWNER, "слон е восемь", request, opened.state)
    replayed = await conversation.handle(OWNER, "слон е восемь", request, opened.state)

    assert replayed.speech == first.speech
    assert "Задача решена" in replayed.speech.text


async def test_an_illegal_puzzle_move_is_explained_and_an_ambiguous_one_asked_about(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "дай задачу", context(1, new=True))

    illegal = await conversation.handle(OWNER, "ладья на а восемь", context(2), opened.state)
    ambiguous = await conversation.handle(OWNER, "ладья на е один", context(3), opened.state)

    assert "не решает" not in illegal.speech.text
    assert "Уточните:" in ambiguous.speech.text
    assert ambiguous.state.clarification is not None
    stored = attempt(session_factory, MATE_IN_TWO)
    assert (stored.node, stored.mistakes) == (0, 0)


async def test_a_game_command_leaves_the_puzzle_and_reaches_the_game(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "дай задачу", context(1, new=True))

    started = await conversation.handle(OWNER, "новая игра", context(2), opened.state)

    assert "Новая партия" in started.speech.text
    assert puzzles.find_open(OWNER) is None


async def test_declining_a_new_game_keeps_the_open_puzzle(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    game = await conversation.handle(OWNER, "", context(1))
    opened = await conversation.handle(OWNER, "дай задачу", context(2), game.state)

    prompt = await conversation.handle(OWNER, "новая игра", context(3), opened.state)
    assert puzzles.find_open(OWNER) is not None

    declined = await conversation.handle(OWNER, "нет", context(4), prompt.state)
    assert "отмен" in declined.speech.text or "Хорошо" in declined.speech.text
    assert puzzles.find_open(OWNER) is not None


async def test_an_unfinished_puzzle_is_resumed_as_a_puzzle_not_as_a_game(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    started = await conversation.handle(OWNER, "", context(1))
    await conversation.handle(OWNER, "дай задачу", context(2), started.state)

    prompt = await conversation.handle(OWNER, "", context(3, new=True), started.state)
    resumed = await conversation.handle(OWNER, "да", context(4), prompt.state)

    assert "задача" in prompt.speech.text
    assert "партия" not in prompt.speech.text
    assert "Задача, ход" in resumed.speech.text


async def test_declining_the_resumed_puzzle_gives_the_game_back(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    started = await conversation.handle(OWNER, "", context(1))
    await conversation.handle(OWNER, "дай задачу", context(2), started.state)
    prompt = await conversation.handle(OWNER, "", context(3, new=True), started.state)

    declined = await conversation.handle(OWNER, "нет", context(4), prompt.state)
    played = await conversation.handle(OWNER, "пешка е четыре", context(5), declined.state)

    assert puzzles.find_open(OWNER) is None
    assert "Ваш ход: пешка e2 e4" in played.speech.text


@pytest.mark.parametrize("utterance", ["какая задача", "что за задача", "повтори задание"])
async def test_asking_about_the_task_with_none_open_leaves_the_game_alone(
    utterance: str,
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    puzzles = service(session_factory, MATE_IN_TWO)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    started = await conversation.handle(OWNER, "", context(1))
    played = await conversation.handle(OWNER, "пешка е четыре", context(2), started.state)

    asked = await conversation.handle(OWNER, utterance, context(3), played.state)
    moved = await conversation.handle(OWNER, "конь же эф три", context(4), asked.state)

    assert puzzles.find_open(OWNER) is None
    assert "Сейчас нет задачи" in asked.speech.text
    assert asked.state.game_id == played.state.game_id
    assert asked.state.revision == played.state.revision
    assert "конь g1 f3" in moved.speech.text


def test_puzzle_commands_are_routed_before_the_game_commands() -> None:
    assert route("дай задачу").kind is CommandKind.PUZZLE
    assert route("еще задачу").kind is CommandKind.PUZZLE
    assert route("выйти из задач").puzzle == PuzzleRequest(PuzzleQuestion.EXIT)
    assert route("покажи решение").puzzle == PuzzleRequest(PuzzleQuestion.SOLUTION)
    assert route("повтори задачу").puzzle == PuzzleRequest(PuzzleQuestion.REPEAT)
    assert route("какая задача").puzzle == PuzzleRequest(PuzzleQuestion.REPEAT)
    assert route("какая сейчас задача").puzzle == PuzzleRequest(PuzzleQuestion.REPEAT)
    assert route("повтори задание").puzzle == PuzzleRequest(PuzzleQuestion.REPEAT)
    assert route("какие задачи я решал").puzzle == PuzzleRequest(PuzzleQuestion.HISTORY)
    assert route("задача на мат в два").puzzle == PuzzleRequest(PuzzleQuestion.START, theme="mateIn2")
    assert route("следующая задача на вилку").puzzle == PuzzleRequest(PuzzleQuestion.NEXT, theme="fork")
    # A game command that merely mentions another game stays a game command.
    assert route("сыграем еще партию").kind is CommandKind.REMATCH
    assert route("сдаюсь", chess.Board()).kind is CommandKind.RESIGN


def test_daily_challenge_rolls_over_at_moscow_midnight(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 23, 20, 59, 59, tzinfo=UTC)

    class Clock:
        @staticmethod
        def now(tz):
            return now.astimezone(tz)

    monkeypatch.setattr(puzzle_service, "datetime", Clock)
    puzzles = service(session_factory)
    daily = PuzzleRequest(PuzzleQuestion.DAILY)
    for phrase in ("задача дня", "дай задачу дня", "покажи задачу дня"):
        assert route(phrase).puzzle == daily
    assert route("не давай задачу дня").puzzle is None
    first = puzzles.answer(OWNER, daily, context(1), None)
    opened = open_puzzle(puzzles)
    assert opened.attempt.puzzle_id.startswith("20261223:")
    other = "q" * 64
    assert puzzles.answer(other, daily, context(2), None).speech == first.speech
    puzzles.hint(OWNER, opened, context(3))
    hinted = open_puzzle(puzzles)
    assert hinted.attempt.hints == 1
    assert "не засчитается" in puzzles.answer(OWNER, daily, context(4), hinted).speech.text
    assert open_puzzle(puzzles) == hinted
    previous = open_puzzle(puzzles, other)
    now = datetime(2026, 12, 23, 21, tzinfo=UTC)
    assert puzzles.answer(OWNER, daily, context(1), hinted) == first
    assert puzzles.find_open(OWNER) is None
    puzzles.answer(OWNER, daily, context(5), None)
    today = open_puzzle(puzzles)
    assert today.attempt.puzzle_id.startswith("20261224:")
    assert today.puzzle.id != opened.puzzle.id
    assert today.attempt.hints == 0
    assert puzzles.find_open(other) is None
    puzzles.play(OWNER, today, today.expected, context(6))
    assert profile(session_factory).clean_streak == 0
    practice = service(session_factory, MATE_IN_ONE)
    start(practice, 7)
    regular = open_puzzle(practice)
    assert regular.attempt.puzzle_id == MATE_IN_ONE
    assert "уже решили" in puzzles.answer(OWNER, daily, context(8), regular).speech.text
    assert open_puzzle(practice) == regular
    assert profile(session_factory).clean_streak == 0
    late = puzzles.play(other, previous, previous.expected, context(9))
    assert "Новая задача" in late.speech.text
    assert puzzles.personal_stats(other) == (0, 0)


def test_daily_pool_has_distinct_voice_solvable_positions() -> None:
    pool = puzzle_service.daily_catalogue()
    assert len(pool) == 1000
    positions = set()
    for puzzle in pool:
        assert len(f"20261224:{puzzle.id}") <= PUZZLE_ID_LENGTH
        setup, solution = puzzle.moves
        board = chess.Board(puzzle.fen)
        board.push_uci(setup)
        assert len(board.piece_map()) <= 8
        positions.add(board.board_fen())
        spoken = f"{spell_square(solution[:2])} {spell_square(solution[2:])}"
        assert route(spoken, board).move == solution
        board.push_uci(solution)
        assert board.is_checkmate()
    assert len(positions) == len(pool)


@pytest.mark.parametrize("help_kind", ["hint", "solution"])
def test_daily_help_cannot_be_erased_by_reopening(session_factory: sessionmaker[Session], help_kind: str) -> None:
    puzzles = service(session_factory)
    daily = PuzzleRequest(PuzzleQuestion.DAILY)
    puzzles.answer(OWNER, daily, context(1), None)
    current = open_puzzle(puzzles)
    if help_kind == "hint":
        puzzles.hint(OWNER, current, context(2))
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.EXIT), context(3), open_puzzle(puzzles))
    else:
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(2), current)
    puzzles.answer(OWNER, daily, context(4), None)
    reopened = open_puzzle(puzzles)
    reply = puzzles.play(OWNER, reopened, reopened.expected, context(5))
    assert "не входит в серию" in reply.speech.text
    assert profile(session_factory).clean_streak == 0
    assert attempt(session_factory, current.attempt.puzzle_id).streak == 0


def test_daily_rewards_count_calendar_days_and_replay_once(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2026, 12, 28)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: day)
    puzzles = service(session_factory)
    daily = PuzzleRequest(PuzzleQuestion.DAILY)
    for i in range(10):
        puzzles.answer(OWNER, daily, context(i * 10 + 1), None)
        current = open_puzzle(puzzles)
        if i == 7:
            puzzles.hint(OWNER, current, context(i * 10 + 2))
            current = open_puzzle(puzzles)
        else:
            puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.REPEAT), context(i * 10 + 2), current)
        move = context(i * 10 + 3)
        result = puzzles.play(OWNER, current, current.expected, move)
        assert puzzles.play(OWNER, current, current.expected, move) == result
        expected = i + 1 if i < 7 else (0 if i == 7 else 1)
        assert attempt(session_factory, current.attempt.puzzle_id).streak == expected
        if i == 2:
            assert "Три дня подряд" in result.speech.text
        if i == 6:
            assert "Целая неделя" in result.speech.text
        query = puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.STREAK), context(i * 10 + 4), None)
        assert (f"Ваша серия — {expected} " if expected else "Серии пока нет.") in query.speech.text
        day += timedelta(days=2 if i == 8 else 1)


@pytest.mark.parametrize("phrase", ["помоги решить задачу", "помоги с задачей", "дай подсказку"])
async def test_requesting_puzzle_help_keeps_the_position_and_disqualifies_the_solve(
    session_factory: sessionmaker[Session], offline_settings: Settings, phrase: str
) -> None:
    puzzles = service(session_factory)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "задача дня", context(1, new=True))
    before = open_puzzle(puzzles)
    reply = await conversation.handle(OWNER, phrase, context(2), opened.state)
    assert reply.speech.text == "С подсказкой день не засчитается. Подсказать?"
    assert open_puzzle(puzzles) == before
    confirmed = await conversation.handle(OWNER, "да", context(3), reply.state)
    assert "Подсказка:" in confirmed.speech.text and "решение — мат" not in confirmed.speech.text
    assert confirmed.state.pending_action is None
    after = open_puzzle(puzzles)
    assert before.puzzle == after.puzzle
    assert after.attempt.hints == 1
    solved = puzzles.play(OWNER, after, after.expected, context(4))
    assert "не входит в серию" in solved.speech.text
    assert profile(session_factory).clean_streak == 0


@pytest.mark.parametrize("days", [3, 7, 14, 30, 100, 365])
def test_daily_milestones_reward_long_runs(days: int) -> None:
    assert "!" in puzzle_service._daily_praise(days)
    assert not puzzle_service._daily_praise(0)


@pytest.mark.parametrize(
    "phrase",
    [
        "Сколько дней в моей серии?",
        "Сколько дней длится моя серия?",
        "Сколько игроков меня обгоняют?",
        "Сколько дней подряд я решаю задачу дня?",
        "Сколько дней я решаю задачи подряд?",
        "Сколько дней подряд я решаю задачи?",
        "Сколько игроков впереди меня?",
        "Сколько человек меня опережают?",
        "У скольких игроков серия длиннее моей?",
        "Сколько игроков выше меня?",
        "Сколько людей впереди меня?",
    ],
)
def test_daily_streak_questions(phrase: str) -> None:
    assert route(phrase).puzzle == PuzzleRequest(PuzzleQuestion.DAILY_STREAK)


@pytest.mark.parametrize("phrase", ["Моя серия", "Какая у меня серия?"])
def test_general_streak_questions(phrase: str) -> None:
    assert route(phrase).puzzle == PuzzleRequest(PuzzleQuestion.STREAK)


def test_daily_credit_varies_and_keeps_milestones() -> None:
    rewards = [puzzle_service._daily_praise(days) for days in range(1, 9)]
    assert len({reward.split("!")[0] for reward in rewards[1:]}) >= 3
    assert "Первый день" in rewards[0]
    assert "Три дня подряд" in rewards[2]
    assert "Целая неделя" in rewards[6]
    assert all(len(reward) <= 52 for reward in rewards)
    assert not puzzle_service._daily_praise(0)


async def test_daily_help_confirmation_expires_with_the_attempt(
    session_factory: sessionmaker[Session], offline_settings: Settings
) -> None:
    puzzles = service(session_factory, MATE_IN_ONE)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    opened = await conversation.handle(OWNER, "задача дня", context(1, new=True))
    warning = await conversation.handle(OWNER, "подскажи", context(2), opened.state)
    start(puzzles, 3)
    practice = open_puzzle(puzzles)
    stale = await conversation.handle(OWNER, "да", context(4), warning.state)
    assert "изменилась" in stale.speech.text
    assert open_puzzle(puzzles) == practice
    immediate = await conversation.handle(OWNER, "подскажи", context(5), stale.state)
    assert "Подсказка:" in immediate.speech.text


@pytest.mark.parametrize(
    "phrase, response, answer",
    [
        ("подскажи", "да подскажи", "Подсказка:"),
        ("покажи решение", "да покажи решение", "Решение:"),
    ],
)
async def test_daily_help_warning_names_the_streak_at_risk(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    phrase: str,
    response: str,
    answer: str,
) -> None:
    day = date(2026, 12, 1)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: day)
    puzzles = service(session_factory)
    for i in range(7):
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.DAILY), context(2 * i), None)
        opened = open_puzzle(puzzles)
        puzzles.play(OWNER, opened, opened.expected, context(2 * i + 1))
        day += timedelta(days=1)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    today = await conversation.handle(OWNER, "задача дня", context(15, new=True))
    warning = await conversation.handle(OWNER, phrase, context(16), today.state)
    assert "из 7 дней" in warning.speech.text and "прервёт" in warning.speech.text
    assert len(warning.speech.text) <= 65
    confirmed = await conversation.handle(OWNER, response, context(17), warning.state)
    assert answer in confirmed.speech.text
    score = await conversation.handle(OWNER, "какая у меня серия", context(18), confirmed.state)
    assert "Серии пока нет." in score.speech.text


def test_daily_ranking_addresses_the_player(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    today = date(2026, 12, 23)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: today)
    key = puzzle_service._daily_key(today)
    now = datetime(2026, 12, 23, 10)
    with session_factory.begin() as db:
        for owner, days in ((OWNER, 7), ("a" * 64, 8), ("b" * 64, 9), ("c" * 64, 10)):
            db.add(UsageUserRow(owner_key=owner, traffic_source="real", first_seen_at=now, last_seen_at=now))
            db.add(PuzzleAttemptRow(owner_key=owner, puzzle_id=key, status="solved", streak=days))
    reply = service(session_factory).answer(OWNER, PuzzleRequest(PuzzleQuestion.DAILY_STREAK), context(1), None)
    assert reply.speech.text == "Ваша серия — 7 дней. Впереди вас 3 игрока."


def test_wrong_daily_move_keeps_streak_until_a_hint_or_midnight(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2026, 12, 23)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: day)
    puzzles = service(session_factory)
    daily = PuzzleRequest(PuzzleQuestion.DAILY)
    stats = PuzzleRequest(PuzzleQuestion.DAILY_STREAK)
    puzzles.answer(OWNER, daily, context(1), None)
    yesterday = open_puzzle(puzzles)
    puzzles.play(OWNER, yesterday, yesterday.expected, context(2))
    day += timedelta(days=1)
    puzzles.answer(OWNER, daily, context(3), None)
    today = open_puzzle(puzzles)
    board = today.board()
    wrong = next(m.uci() for m in board.legal_moves if not board.san(m).endswith("#"))
    first = puzzles.play(OWNER, today, wrong, context(4))
    assert "ещё раз" in first.speech.text
    assert puzzles.play(OWNER, today, wrong, context(4)) == first
    retried = open_puzzle(puzzles)
    assert retried.attempt.mistakes == 1 and retried.eligible_today()
    assert "1 день" in puzzles.answer(OWNER, stats, context(5), retried).speech.text
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.EXIT), context(6), retried)
    puzzles.answer(OWNER, daily, context(7), None)
    reopened = open_puzzle(puzzles)
    assert reopened.eligible_today() and reopened.puzzle == today.puzzle
    solved = puzzles.play(OWNER, reopened, reopened.expected, context(8))
    assert "2 дня" in solved.speech.text
    repeated = puzzles.answer(OWNER, daily, context(9), None)
    assert "2 дня" in repeated.speech.text and "завтра" in repeated.speech.text.lower()
    assert puzzles.find_open(OWNER) is None
    assert profile(session_factory) == PuzzleProfile(OWNER)


def test_daily_reveals_do_not_demote_practice(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory)
    baseline = PuzzleProfile(OWNER, clean_streak=2)
    store_profile(session_factory, baseline)
    for offset in (0, 2):
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.DAILY), context(1 + offset), None)
        puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.SOLUTION), context(2 + offset), open_puzzle(puzzles))
    assert profile(session_factory) == baseline


def test_daily_hints_are_piece_square_move(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: date(2026, 12, 23))
    puzzles = service(session_factory)
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.DAILY), context(1), None)
    current = open_puzzle(puzzles)
    first = puzzles.hint(OWNER, current, context(2))
    assert "ладья" in first.speech.text.lower()
    assert puzzles.hint(OWNER, current, context(2)) == first
    second = puzzles.hint(OWNER, open_puzzle(puzzles), context(3))
    assert "h1" in second.speech.text
    third = puzzles.hint(OWNER, open_puzzle(puzzles), context(4))
    assert "g1" in third.speech.text and "h1" in third.speech.text


def test_next_candidates_never_include_daily_or_just_solved_practice(
    session_factory: sessionmaker[Session],
) -> None:
    reserved = {p.id for p in puzzle_service.daily_catalogue()}

    class StrictChoice(random.Random):
        previous = ""

        def choice(self, seq):
            assert seq
            assert not {entry.id for entry in seq} & (reserved | {self.previous})
            self.previous = seq[0].id
            return seq[0]

    puzzles = PuzzleService(session_factory, StrictChoice())
    daily = PuzzleRequest(PuzzleQuestion.DAILY)
    puzzles.answer(OWNER, daily, context(1), None)
    current = open_puzzle(puzzles)
    puzzles.play(OWNER, current, current.expected, context(2))
    for i, theme in enumerate(("mateIn1", "mateIn1", None, "mateIn2", "fork")):
        request = PuzzleRequest(PuzzleQuestion.NEXT, theme=theme)
        puzzles.answer(OWNER, request, context(3 + i * 2), None)
        practice = open_puzzle(puzzles)
        if i < 2:
            puzzles.play(OWNER, practice, practice.expected, context(4 + i * 2))
        else:
            puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.EXIT), context(4 + i * 2), practice)


@pytest.mark.parametrize(
    "n,expected",
    [
        (0, "игроков"),
        (1, "игрок"),
        (2, "игрока"),
        (4, "игрока"),
        (5, "игроков"),
        (11, "игроков"),
        (12, "игроков"),
        (13, "игроков"),
        (14, "игроков"),
        (21, "игрок"),
        (22, "игрока"),
        (101, "игрок"),
    ],
)
def test_daily_rank_plural_forms(n: int, expected: str) -> None:
    assert puzzle_service.plural_form(n, ("игрок", "игрока", "игроков")) == expected


async def test_stale_help_confirmation_cannot_spend_credit_after_a_wrong_move_or_midnight(
    session_factory: sessionmaker[Session], offline_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = date(2026, 12, 23)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: day)
    puzzles = service(session_factory)
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings, puzzles)
    today = await conversation.handle(OWNER, "хочу задачу дня", context(1, new=True))
    warning = await conversation.handle(OWNER, "подскажи", context(2), today.state)
    current = open_puzzle(puzzles)
    board = current.board()
    wrong = next(m.uci() for m in board.legal_moves if not board.san(m).endswith("#"))
    puzzles.play(OWNER, current, wrong, context(3))
    stale = await conversation.handle(OWNER, "да", context(4), warning.state)
    assert "изменилась" in stale.speech.text
    assert open_puzzle(puzzles).eligible_today()
    again = await conversation.handle(OWNER, "покажи решение", context(5), stale.state)
    assert "день не засчитается" in again.speech.text
    day += timedelta(days=1)
    after = await conversation.handle(OWNER, "да", context(6), again.state)
    assert "изменилась" in after.speech.text
    assert puzzles.find_open(OWNER) is None
    await conversation.handle(OWNER, "открой задачу дня", context(7), after.state)
    assert open_puzzle(puzzles).eligible_today()


def test_daily_hint_and_solve_race_cannot_award_both(session_factory: sessionmaker[Session]) -> None:
    puzzles = service(session_factory)
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.DAILY), context(1), None)
    current = open_puzzle(puzzles)
    barrier = Barrier(2, timeout=5)

    def solve():
        barrier.wait()
        return puzzles.play(OWNER, current, current.expected, context(2))

    def hint():
        barrier.wait()
        return puzzles.hint(OWNER, current, context(3))

    with ThreadPoolExecutor(max_workers=2) as workers:
        result = workers.submit(solve)
        help_result = workers.submit(hint)
        solved, helped = result.result(), help_result.result()
    stored = attempt(session_factory, current.attempt.puzzle_id)
    assert (stored.streak, stored.hints) in {(1, 0), (0, 1)}
    assert ("Первый день" in solved.speech.text) == (stored.streak == 1)
    assert ("Подсказка:" in helped.speech.text) == (stored.hints == 1)
    assert puzzles.play(OWNER, current, current.expected, context(2)) == solved
    assert puzzles.hint(OWNER, current, context(3)) == helped


def test_daily_schedule_is_independent_of_catalogue_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from yura_chess.domain import puzzle as domain

    day = date(2026, 12, 23)
    expected = puzzle_service._daily_key(day)
    shuffled = list(domain.daily_catalogue())
    random.Random(67).shuffle(shuffled)
    monkeypatch.setattr(domain, "daily_catalogue", lambda: tuple(shuffled))
    domain.daily_schedule.cache_clear()
    try:
        assert puzzle_service._daily_key(day) == expected
        assert puzzle_service._daily_key(day + timedelta(days=1)) != expected
    finally:
        domain.daily_schedule.cache_clear()


@pytest.mark.parametrize("n,unit", [(1, "дня"), (2, "дней"), (11, "дней"), (21, "дня"), (22, "дней"), (101, "дня")])
def test_streak_warning_uses_genitive_days(
    session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, n: int, unit: str
) -> None:
    day = date(2026, 12, 23)
    monkeypatch.setattr(puzzle_service, "_moscow_day", lambda: day)
    with session_factory.begin() as db:
        db.add(
            PuzzleAttemptRow(
                owner_key=OWNER, puzzle_id=puzzle_service._daily_key(day - timedelta(days=1)), status="solved", streak=n
            )
        )
    puzzles = service(session_factory)
    puzzles.answer(OWNER, PuzzleRequest(PuzzleQuestion.DAILY), context(1), None)
    warning = puzzles.help_warning(open_puzzle(puzzles), PuzzleQuestion.HINT)
    assert f"из {n} {unit}." in warning.text
