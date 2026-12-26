"""Reviewing a finished game — against a real MariaDB, never a real engine."""

from __future__ import annotations

import asyncio
import io
from datetime import datetime

import chess
import chess.pgn
import pytest
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.adapters.alice.models import TTS_LIMIT
from yura_chess.application.command_router import CommandKind, ReviewQuestion, ReviewRequest, route
from yura_chess.application.conversation import ConversationService, ConversationState
from yura_chess.application.game_service import RequestContext
from yura_chess.application.review_precomputer import ReviewPrecomputer
from yura_chess.application.review_service import PLIES_PER_REQUEST, ReviewService
from yura_chess.domain.analysis import (
    AnalysisCheckpoint,
    AnalysisEngineSettings,
    MoveCandidate,
    PositionAnalysis,
    Score,
    position_hash,
)
from yura_chess.domain.game import EngineSettings, GameMode, GameState, GameStatus, PlayerColor
from yura_chess.domain.preferences import PlayerPreferences
from yura_chess.domain.review import ReviewSection
from yura_chess.engine.stockfish import EngineSearchTimeoutError, EngineUnavailableError
from yura_chess.presentation import pgn
from yura_chess.settings import Settings
from yura_chess.storage.analysis_repository import AnalysisRepository
from yura_chess.storage.database import session_scope
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.preferences_repository import PreferencesRepository
from yura_chess.storage.review_repository import ReviewRepository

pytestmark = pytest.mark.anyio

OWNER = "r" * 64

# 1. f3 e5 2. g4 Qh4#: White's two moves are the losses the review must find.
FOOLS_MATE = ("f2f3", "e7e5", "g2g4", "d8h4")

MATE_IN_ONE_FEN = "6k1/5ppp/8/8/8/8/8/R5RK w - - 0 1"

# Eighteen legal player moves (36 half-moves) with no position repetitions,
# exceeding PLIES_PER_REQUEST (16) so multi-batch continuation is exercised.
LONG_QUIET_GAME = (
    "a2a3",
    "a7a6",
    "b2b3",
    "b7b6",
    "c2c3",
    "c7c6",
    "d2d3",
    "d7d6",
    "e2e3",
    "e7e6",
    "f2f3",
    "f7f6",
    "g2g3",
    "g7g6",
    "h2h3",
    "h7h6",
    "a3a4",
    "a6a5",
    "b3b4",
    "b6b5",
    "c3c4",
    "c6c5",
    "d3d4",
    "d6d5",
    "e3e4",
    "e6e5",
    "f3f4",
    "f6f5",
    "g3g4",
    "g6g5",
    "h3h4",
    "h6h5",
    "g1f3",
    "g8f6",
    "b1c3",
    "b8c6",
)


class FakeEngine:
    """Values every move from a fixed table; may fail on demand."""

    def __init__(
        self,
        scores: dict[str, int | Score] | None = None,
        analysis_error: Exception | None = None,
        default: int = 0,
        fail_after: int | None = None,
    ) -> None:
        self.scores = scores or {}
        self.analysis_error = analysis_error
        self.default = default
        self.fail_after = fail_after
        self.analysed: list[str] = []
        self.calls: list[tuple[float | None, int | None]] = []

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
        if self.analysis_error is not None:
            raise self.analysis_error
        if self.fail_after is not None and len(self.analysed) >= self.fail_after:
            raise EngineSearchTimeoutError("slow")
        self.analysed.append(board.fen())
        self.calls.append((search_time, candidates))
        lines = []
        for move in board.legal_moves:
            raw = self.scores.get(move.uci(), self.default)
            score = raw if isinstance(raw, Score) else Score(centipawns=raw)
            lines.append(MoveCandidate(move=move.uci(), score=score, principal_variation=(move.uci(),)))
        lines.sort(key=lambda candidate: candidate.score.as_centipawns(), reverse=True)
        return PositionAnalysis(
            fen=board.fen(),
            side_to_move=PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK,
            depth=12,
            candidates=tuple(lines[: candidates or 3]),
        )


def context(message_id: int, *, new: bool = False) -> RequestContext:
    value = f"r{message_id}"
    return RequestContext("shell", "review", value, value.ljust(64, "0"), new)


def finished_game(
    session_factory: sessionmaker[Session],
    moves: tuple[str, ...] = FOOLS_MATE,
    status: GameStatus = GameStatus.FINISHED,
    color: PlayerColor = PlayerColor.WHITE,
    initial_fen: str | None = None,
) -> GameState:
    """Create the exact finished game a review test needs."""
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        state = (
            repository.create_game(OWNER, color, initial_fen=initial_fen)
            if initial_fen is not None
            else repository.create_game(OWNER, color)
        )
        state = repository.append_moves(state.id, OWNER, state.revision, moves, status=status)
        return state


def load(session_factory: sessionmaker[Session], game_id: str) -> GameState:
    with session_scope(session_factory) as session:
        return GameRepository(session).load(game_id, OWNER)


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        ("разбери партию", ReviewQuestion.SUMMARY),
        ("где был перелом", ReviewQuestion.TURNING_POINT),
        ("какая моя главная ошибка", ReviewQuestion.MAIN_MISTAKE),
        ("сколько ошибок я сделал", ReviewQuestion.MISTAKE_COUNT),
        ("продиктуй партию", ReviewQuestion.MOVES),
        ("покажи pgn", ReviewQuestion.PGN),
        ("сыграть эту позицию заново", ReviewQuestion.REPLAY_POSITION),
        ("продолжить разбор", ReviewQuestion.CONTINUE),
        ("выйти из разбора", ReviewQuestion.EXIT),
    ],
)
def test_review_phrases_are_routed_before_the_game_commands(utterance: str, expected: ReviewQuestion) -> None:
    routed = route(utterance, chess.Board())

    assert routed.kind is CommandKind.REVIEW
    assert routed.review is not None
    assert routed.review.question is expected


async def test_the_summary_names_the_result_the_counts_and_the_turning_point(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # Every White move gives up the two pawns the best move was worth.
    engine = FakeEngine(scores={"d2d4": 200}, default=0)
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    reply = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))

    assert "Вы проиграли." in reply.text
    assert "грубых ошибок 2" in reply.text
    assert "Перелом" in reply.text
    assert "порогам" not in reply.text
    assert "сантипешек" not in reply.text
    after = load(session_factory, game.id)
    assert (after.moves, after.revision, after.status) == (game.moves, game.revision, game.status)


async def test_a_claimed_draw_is_reported_as_a_draw_in_speech_and_in_the_pgn(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # Knights back and forth until the starting position has stood three times.
    repetition = ("g1f3", "g8f6", "f3g1", "f6g8") * 2
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=repetition)

    summary = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))
    export = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.PGN))

    assert "вничью" in summary.text
    parsed = chess.pgn.read_game(io.StringIO(export.text))
    assert parsed is not None
    assert parsed.headers["Result"] == "1/2-1/2"


async def test_the_turning_point_is_the_move_that_lost_the_game_not_the_costliest(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    """The first move that gave a playable position away outranks a bigger later loss."""
    # 1. f3 loses a won position; 2. g4 is worse in centipawns but the game was
    # already gone by then.
    engine = FakeEngine(scores={"d2d4": 100, "e7e5": 400, "d8h4": 900}, default=0)
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    turning = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.TURNING_POINT))
    worst = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MAIN_MISTAKE))

    assert "ход 1" in turning.text
    assert "Практичнее было" in turning.text
    assert "ход 2" in worst.text


async def test_a_clean_game_reports_no_significant_mistakes(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)

    reply = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))

    assert "Существенных ошибок" in reply.text


async def test_only_the_player_moves_are_valued(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)

    await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))

    with session_scope(session_factory) as session:
        stored = AnalysisRepository(session).list_for_game(game.id, OWNER)
    assert [point.ply for point in stored] == [0, 2]


async def test_an_existing_checkpoint_is_reused_instead_of_analysed_again(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 200})
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    first = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    analysed_once = len(engine.analysed)
    second = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))

    assert first.text == second.text
    assert len(engine.analysed) == analysed_once


async def test_a_long_game_is_reviewed_in_bounded_batches_and_can_be_continued(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # Eighteen legal player moves, exceeding PLIES_PER_REQUEST (16).
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=LONG_QUIET_GAME, status=GameStatus.RESIGNED)

    partial = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    assert "продолжить разбор" in partial.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(game.id, OWNER)) == PLIES_PER_REQUEST

    complete = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.CONTINUE))

    assert "продолжить разбор" not in complete.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(game.id, OWNER)) == 18


@pytest.mark.parametrize("error", [EngineUnavailableError("busy"), EngineSearchTimeoutError("slow")])
async def test_a_busy_engine_gives_an_honest_partial_review(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    error: Exception,
) -> None:
    service = ReviewService(session_factory, FakeEngine(analysis_error=error), offline_settings)
    game = finished_game(session_factory)

    reply = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))

    assert "продолжить разбор" in reply.text
    assert "Вы проиграли." in reply.text
    assert "не нашел" not in reply.text
    after = load(session_factory, game.id)
    assert (after.moves, after.revision) == (game.moves, game.revision)


async def test_an_incomplete_review_cannot_start_a_training_branch(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = ReviewService(
        session_factory,
        FakeEngine(analysis_error=EngineUnavailableError("busy")),
        offline_settings,
    )
    game = finished_game(session_factory)

    branch_id, speech = await service.start_branch(OWNER, game)

    assert branch_id is None
    assert "продолжить разбор" in speech.text


async def test_a_timeout_halfway_keeps_the_moves_it_managed_to_value(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # One position is valued, the search for the next one never returns.
    engine = FakeEngine(scores={"d2d4": 200}, fail_after=1)
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    interrupted = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    assert "продолжить разбор" in interrupted.text

    engine.fail_after = None
    resumed = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.CONTINUE))

    assert "продолжить разбор" not in resumed.text
    with session_scope(session_factory) as session:
        assert [point.ply for point in AnalysisRepository(session).list_for_game(game.id, OWNER)] == [0, 2]


async def test_the_dictation_pages_through_the_moves_and_stores_its_cursor(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 3
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=moves)

    first = service.dictate(OWNER, game, step=0)
    second = service.dictate(OWNER, game, step=1)

    assert "Ход 1" in first.text
    assert "дальше" in first.text
    assert "Ход 4" in second.text
    with session_scope(session_factory) as session:
        review = ReviewRepository(session).find(game.id, OWNER)
    assert review is not None
    assert (review.section, review.page) == (ReviewSection.MOVES, 1)


async def test_an_open_dictation_does_not_stop_the_analysis_from_finishing(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    """«продолжить разбор» owes the count first; the pages wait for it."""
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=LONG_QUIET_GAME, status=GameStatus.RESIGNED)
    partial = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    assert "продолжить разбор" in partial.text
    service.dictate(OWNER, game, step=0)

    continued = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.CONTINUE))

    assert "продолжить разбор" not in continued.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(game.id, OWNER)) == 18


async def test_a_stored_cursor_lets_a_new_session_continue_the_dictation(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 3
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=moves)
    service.dictate(OWNER, game, step=0)
    service.dictate(OWNER, game, step=1)

    # A fresh service stands for the next Alice session: nothing is carried over.
    resumed = ReviewService(session_factory, FakeEngine(), offline_settings)
    reply = await resumed.answer(OWNER, game, ReviewRequest(ReviewQuestion.CONTINUE))

    assert "Ход 4" in reply.text


async def test_the_pgn_round_trips_into_the_same_final_position(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)

    reply = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.PGN))

    parsed = chess.pgn.read_game(io.StringIO(reply.text))
    assert parsed is not None
    assert parsed.headers["Result"] == "0-1"
    assert parsed.end().board().fen() == game.board().fen()


async def test_a_long_pgn_is_explicitly_a_preview_instead_of_silent_truncation(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 50
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=moves, status=GameStatus.RESIGNED)

    reply = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.PGN))

    assert len(pgn.export(game, None)) > 1024
    assert "сокращ" in reply.text.lower()
    assert "продиктуй партию" in reply.text.lower()
    assert len(reply.text) <= 1024


def test_the_pgn_of_a_game_from_a_custom_position_carries_the_setup_tags() -> None:
    board = chess.Board("4k3/8/8/8/8/8/4P3/4K3 w - - 0 1")
    with_setup = GameState(
        id="branch",
        owner_key=OWNER,
        status=GameStatus.FINISHED,
        player_color=PlayerColor.WHITE,
        initial_fen=board.fen(),
        moves=("e2e4",),
        revision=2,
        engine=EngineSettings(),
        created_at=datetime(2026, 7, 19),
        updated_at=datetime(2026, 7, 19),
    )

    export = pgn.export(with_setup, None)

    parsed = chess.pgn.read_game(io.StringIO(export))
    assert parsed is not None
    assert parsed.headers["FEN"] == board.fen()
    assert parsed.end().board().fen() == with_setup.board().fen()


async def test_the_training_branch_is_a_new_game_and_leaves_the_finished_one_alone(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 200})
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)
    with session_scope(session_factory) as session:
        PreferencesRepository(session).save(PlayerPreferences(owner_key=OWNER, engine_skill_level=17))

    branch_id, speech = await service.start_branch(OWNER, game)

    assert branch_id is not None and branch_id != game.id
    branch = load(session_factory, branch_id)
    assert branch.mode is GameMode.TRAINING
    assert branch.engine.skill_level == 17
    assert branch.status is GameStatus.ACTIVE
    assert branch.is_player_to_move
    assert "тренера" in speech.text
    after = load(session_factory, game.id)
    assert (after.moves, after.revision, after.status) == (game.moves, game.revision, game.status)
    assert after.engine == game.engine


async def test_a_game_that_started_mid_way_keeps_its_own_move_numbers(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    """A branch is numbered from the position it started in, not from ply zero."""
    start_fen = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 4 3"
    engine = FakeEngine(scores={"f1c4": 300})
    service = ReviewService(session_factory, engine, offline_settings)
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        state = repository.create_game(OWNER, PlayerColor.WHITE, initial_fen=start_fen)
        game = repository.append_moves(
            state.id,
            OWNER,
            state.revision,
            ("a2a3", "a7a6", "h2h3", "h7h6"),
            status=GameStatus.FINISHED,
        )

    summary = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))
    dictated = service.dictate(OWNER, game, step=0)

    assert "Перелом — ход 3," in summary.text
    assert "Ход 3" in dictated.text


async def test_a_review_question_before_any_finished_game_says_so(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)

    reply = await conversation.handle(OWNER, "разбери партию", context(1))

    assert "Законченной партии еще нет" in reply.speech.text


async def test_a_review_question_never_touches_a_running_game(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    finished = finished_game(session_factory)
    started = await conversation.handle(OWNER, "новая игра", context(1))
    running = load(session_factory, started.state.game_id or "")

    reply = await conversation.handle(OWNER, "сколько ошибок я сделал", context(2), started.state)

    assert "Существенных ошибок" in reply.speech.text
    assert "порогам" not in reply.speech.text
    assert "сантипешек" not in reply.speech.text
    after = load(session_factory, running.id)
    assert (after.moves, after.revision, after.pending_engine_turn) == (
        running.moves,
        running.revision,
        running.pending_engine_turn,
    )
    assert load(session_factory, finished.id).revision == finished.revision


async def test_next_turns_the_review_page_while_the_review_is_open(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 3
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=moves)
    state = ConversationState(game_id=game.id, revision=game.revision)

    dictated = await conversation.handle(OWNER, "продиктуй партию", context(1), state)
    paged = await conversation.handle(OWNER, "дальше", context(2), dictated.state)

    assert dictated.state.reviewing is True
    assert "Ход 4" in paged.speech.text


async def test_leaving_the_review_gives_next_back_to_the_board(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)
    state = ConversationState(game_id=game.id, revision=game.revision)

    dictated = await conversation.handle(OWNER, "продиктуй партию", context(1), state)
    closed = await conversation.handle(OWNER, "выйти из разбора", context(2), dictated.state)

    assert closed.state.reviewing is False
    with session_scope(session_factory) as session:
        assert ReviewRepository(session).find(game.id, OWNER) is None


async def test_the_training_branch_is_started_only_after_a_confirmation(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 200})
    conversation = ConversationService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)
    state = ConversationState(game_id=game.id, revision=game.revision)

    asked = await conversation.handle(OWNER, "сыграть эту позицию заново", context(1), state)
    assert "«да»" in asked.speech.text
    assert asked.state.game_id == game.id

    confirmed = await conversation.handle(OWNER, "да", context(2), asked.state)

    assert confirmed.state.game_id != game.id
    assert confirmed.speech.tts is not None
    assert offline_settings.alice_sound_start in confirmed.speech.tts
    assert load(session_factory, confirmed.state.game_id or "").mode is GameMode.TRAINING
    after = load(session_factory, game.id)
    assert (after.moves, after.revision, after.status) == (game.moves, game.revision, game.status)


async def test_declining_the_branch_starts_nothing(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)
    state = ConversationState(game_id=game.id, revision=game.revision)

    asked = await conversation.handle(OWNER, "сыграть эту позицию заново", context(1), state)
    declined = await conversation.handle(OWNER, "нет", context(2), asked.state)

    assert declined.state.game_id == game.id
    with session_scope(session_factory) as session:
        assert GameRepository(session).find_latest(OWNER) is not None
    assert load(session_factory, game.id).revision == game.revision


async def test_the_summary_offered_when_the_game_ends_answers_the_next_utterance(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    with session_scope(session_factory) as session:
        game = GameRepository(session).create_game(OWNER, PlayerColor.WHITE, initial_fen=MATE_IN_ONE_FEN)

    mated = await conversation.handle(
        OWNER,
        "ладья а один а восемь",
        context(1),
        ConversationState(game_id=game.id, revision=game.revision),
    )
    summary = await conversation.handle(OWNER, "разбери партию", context(2), mated.state)

    assert "разобрать партию" in mated.speech.text
    assert "Вы выиграли." in summary.speech.text


async def test_the_words_a_player_uses_for_their_mistakes_reach_the_same_summary(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)
    state = ConversationState(game_id=game.id, revision=game.revision)

    asked = await conversation.handle(OWNER, "какие у меня ошибки", context(1), state)
    canonical = await conversation.handle(OWNER, "разбери партию", context(2), state)

    assert asked.speech.text == canonical.speech.text
    assert len(asked.speech.spoken()) <= TTS_LIMIT
    assert "Скажите «где перелом», «главная ошибка» или «продиктуй ходы»." in asked.speech.text


async def test_a_review_asked_during_a_running_game_says_to_finish_it_first(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    started = await conversation.handle(OWNER, "новая игра", context(1))

    reply = await conversation.handle(OWNER, "разобрать партию", context(2), started.state)

    assert reply.speech.text == "Сейчас партия еще идет. Доиграйте ее, потом скажите «разбери партию»."


async def test_a_review_of_another_owners_game_reads_nothing(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    """A forged game id must not open a review or reveal another player's analysis."""
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory)
    stranger = "s" * 64

    reply = await conversation.handle(
        stranger,
        "разбери партию",
        context(1),
        ConversationState(game_id=game.id, revision=game.revision),
    )

    assert "Законченной партии еще нет" in reply.speech.text
    with session_scope(session_factory) as session:
        assert ReviewRepository(session).find(game.id, stranger) is None
        assert AnalysisRepository(session).list_for_game(game.id, stranger) == ()


async def test_the_puzzle_offered_when_the_game_ends_does_not_take_the_review_away(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    with session_scope(session_factory) as session:
        game = GameRepository(session).create_game(OWNER, PlayerColor.WHITE, initial_fen=MATE_IN_ONE_FEN)

    mated = await conversation.handle(
        OWNER,
        "ладья а один а восемь",
        context(1),
        ConversationState(game_id=game.id, revision=game.revision),
    )
    puzzle = await conversation.handle(OWNER, "решить задачу", context(2), mated.state)
    summary = await conversation.handle(OWNER, "разобрать партию", context(3), puzzle.state)

    assert "решить задачу" in mated.speech.text
    assert puzzle.card is not None
    assert puzzle.card.title == "Задача"
    assert "Вы выиграли." in summary.speech.text


async def test_partial_review_is_honest_about_incomplete_analysis(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    game = finished_game(session_factory)
    unavailable = ReviewService(
        session_factory, FakeEngine(analysis_error=EngineUnavailableError("busy")), offline_settings
    )

    for question in (
        ReviewQuestion.SUMMARY,
        ReviewQuestion.MISTAKE_COUNT,
        ReviewQuestion.TURNING_POINT,
        ReviewQuestion.MAIN_MISTAKE,
    ):
        zero_reply = await unavailable.answer(OWNER, game, ReviewRequest(question))
        assert "Пока не удалось оценить ни одного хода." in zero_reply.text
        assert zero_reply.text.count("продолжить разбор") == 1

    partial_engine = FakeEngine(scores={"d2d4": 250}, fail_after=2)
    partial_service = ReviewService(session_factory, partial_engine, offline_settings)

    summary = await partial_service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))
    counts = await partial_service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    turning = await partial_service.answer(OWNER, game, ReviewRequest(ReviewQuestion.TURNING_POINT))
    worst = await partial_service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MAIN_MISTAKE))

    for partial_reply in (summary, counts, turning, worst):
        assert "Пока разобрал 1 из 2." in partial_reply.text
        assert partial_reply.text.count("продолжить разбор") == 1
    assert "продиктуй ходы" not in summary.text
    assert turning.text.startswith("Возможный перелом")
    assert "сыграть эту позицию заново" not in turning.text
    assert worst.text.startswith("Пока самая серьёзная ошибка")
    assert "сыграть эту позицию заново" not in worst.text


async def test_review_names_forced_mate_instead_of_hundred_pawns(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": Score(centipawns=50), "d8h4": Score(mate_in=1)}, default=0)
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    worst = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MAIN_MISTAKE))

    assert "форсированный мат" in worst.text
    assert "100." not in worst.text


async def test_review_stops_within_wall_clock_budget_and_reuses_best_move(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yura_chess.application import review_service as review_module

    clock = [0.0]

    class SlowFakeEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            clock[0] += 1.2
            return await super().analyse(board, search_time=search_time, candidates=candidates)

    monkeypatch.setattr(review_module, "monotonic", lambda: clock[0])

    # Long game (8 player plies): must stop well before PLIES_PER_REQUEST once the budget elapses.
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 4
    slow_engine = SlowFakeEngine(scores={"d2d4": 250}, default=0)
    service = ReviewService(session_factory, slow_engine, offline_settings)
    long_game = finished_game(session_factory, moves=moves, status=GameStatus.RESIGNED)

    partial = await service.answer(OWNER, long_game, ReviewRequest(ReviewQuestion.SUMMARY))

    assert "продолжить разбор" in partial.text
    with session_scope(session_factory) as session:
        stored = AnalysisRepository(session).list_for_game(long_game.id, OWNER)
    assert 1 <= len(stored) < PLIES_PER_REQUEST

    # Complete summary reuses the best move seen during valuation without an extra analyse() call.
    clock[0] = 0.0
    fast_engine = FakeEngine(scores={"d2d4": 250}, default=0)
    fast_service = ReviewService(session_factory, fast_engine, offline_settings)
    short_game = finished_game(session_factory)

    summary = await fast_service.answer(OWNER, short_game, ReviewRequest(ReviewQuestion.SUMMARY))

    assert "Практичнее было" in summary.text
    # Two player plies valued (each calls before + after because f2f3/g2g4 aren't in top 3) = 4 calls,
    # NOT 5 (no redundant engine call for _better_move).
    assert len(fast_engine.analysed) == 4

    # Worst-case review timings (0.75 s = 0.5 s deadline + 0.25 s grace) must never
    # launch a late search past the 4.5 s webhook budget (latest start = 3.30 s).
    durations = iter((0.75, 0.75, 0.75, 0.75, 0.75, 0.75))
    clock[0] = 0.0

    class VariableSlowEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            clock[0] += next(durations)
            return await super().analyse(board, search_time=search_time, candidates=candidates)

    variable_engine = VariableSlowEngine(scores={"d2d4": 250}, default=0)
    variable_service = ReviewService(session_factory, variable_engine, offline_settings)
    long_bounded = finished_game(session_factory, moves=LONG_QUIET_GAME[:12], status=GameStatus.RESIGNED)
    bounded = await variable_service.answer(OWNER, long_bounded, ReviewRequest(ReviewQuestion.SUMMARY), deadline=4.5)
    assert clock[0] < 4.5
    assert "продолжить разбор" in bounded.text
    assert len(variable_engine.analysed) == 5

    # Past latest_search_start (3.30 s), even the first ply does not start.
    late_engine = FakeEngine(scores={"d2d4": 250}, default=0)
    late_service = ReviewService(session_factory, late_engine, offline_settings)
    fools_late = finished_game(session_factory)
    clock[0] = 3.4
    too_late = await late_service.answer(OWNER, fools_late, ReviewRequest(ReviewQuestion.SUMMARY), deadline=4.5)
    assert late_engine.analysed == []
    assert "Пока не удалось оценить ни одного хода" in too_late.text

    # With 2.1 s already elapsed and 0.65 s per search, the first ply completes and persists progress.
    clock[0] = 2.1
    slow_ply_durations = iter((0.65, 0.65, 0.65))

    class ProgressEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            clock[0] += next(slow_ply_durations)
            return await super().analyse(board, search_time=search_time, candidates=candidates)

    progress_service = ReviewService(session_factory, ProgressEngine(scores={"d2d4": 250}, default=0), offline_settings)
    fools_progress = finished_game(session_factory)
    progressed = await progress_service.answer(
        OWNER, fools_progress, ReviewRequest(ReviewQuestion.SUMMARY), deadline=4.5
    )
    assert clock[0] < 4.5
    assert "Пока разобрал 1 из 2." in progressed.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(fools_progress.id, OWNER)) == 1

    # Asking MISTAKE_COUNT after dictation leaves MOVES, so CONTINUE finishes and returns the mistake count.
    clock[0] = 0.0
    step_durations = iter((1.8, 1.8, 0.1, 0.1))

    class StepEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            clock[0] += next(step_durations, 0.1)
            return await super().analyse(board, search_time=search_time, candidates=candidates)

    step_service = ReviewService(session_factory, StepEngine(scores={"d2d4": 250}, default=0), offline_settings)
    dictated_game = finished_game(session_factory)
    step_service.dictate(OWNER, dictated_game, step=0)
    first_partial = await step_service.answer(OWNER, dictated_game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    assert "продолжить разбор" in first_partial.text
    clock[0] = 0.0
    finished_reply = await step_service.answer(OWNER, dictated_game, ReviewRequest(ReviewQuestion.CONTINUE))
    assert "Ход 1." not in finished_reply.text
    assert "грубых ошибок" in finished_reply.text


async def test_fast_review_profile_uses_120ms_single_pv_and_preserves_trainer_checkpoints(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 250}, default=0)
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    # Pre-seed ply 0 with a deeper 500 ms trainer checkpoint.
    trainer_cp = AnalysisCheckpoint(
        game_id=game.id,
        owner_key=OWNER,
        ply=0,
        position_hash=position_hash(game.initial_fen),
        score_before=Score(centipawns=30),
        score_after=Score(centipawns=-100),
        centipawn_loss=130,
        engine=AnalysisEngineSettings(depth=18, search_time_ms=500, skill_level=20),
    )
    with session_scope(session_factory) as session:
        AnalysisRepository(session).upsert(trainer_cp)

    await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))

    assert all(call == (0.12, 1) for call in engine.calls)
    with session_scope(session_factory) as session:
        stored = {cp.ply: cp for cp in AnalysisRepository(session).list_for_game(game.id, OWNER)}
    assert stored[0].engine.search_time_ms == 500
    assert stored[0].centipawn_loss == 130
    assert stored[2].engine.search_time_ms == 120


async def test_review_handles_alternative_mate_in_one_stalemate_and_fivefold_repetition(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # FEN with four mates in one; MultiPV=1 engine picks g6h5#, player played g6g7#.
    alt_mate_fen = "7k/5K2/6Q1/8/8/8/8/8 w - - 0 1"

    class StrictTerminalEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            if board.is_game_over():
                side = PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK
                return PositionAnalysis(fen=board.fen(), side_to_move=side, depth=0, candidates=())
            self.analysed.append(board.fen())
            side = PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK
            best = "g6h5" if board.fen() == alt_mate_fen else next(iter(board.legal_moves)).uci()
            return PositionAnalysis(
                fen=board.fen(),
                side_to_move=side,
                depth=12,
                candidates=(MoveCandidate(move=best, score=Score(mate_in=1)),),
            )

    mate_engine = StrictTerminalEngine()
    mate_service = ReviewService(session_factory, mate_engine, offline_settings)
    mate_game = finished_game(session_factory, moves=("g6g7",), initial_fen=alt_mate_fen, status=GameStatus.FINISHED)

    mate_reply = await mate_service.answer(OWNER, mate_game, ReviewRequest(ReviewQuestion.SUMMARY))
    assert "продолжить разбор" not in mate_reply.text
    assert "Существенных ошибок я не нашёл." in mate_reply.text
    assert len(mate_engine.analysed) == 1
    with session_scope(session_factory) as session:
        mate_cp = AnalysisRepository(session).find(mate_game.id, OWNER, 0)
    assert mate_cp is not None and mate_cp.centipawn_loss == 0 and mate_cp.score_after == Score(mate_in=1)

    # Stalemate from winning position scores 0 cp -> blunder without searching terminal board.
    stalemate_fen = "7k/5K2/8/6Q1/8/8/8/8 w - - 0 1"
    stalemate_engine = StrictTerminalEngine()
    stalemate_service = ReviewService(session_factory, stalemate_engine, offline_settings)
    stalemate_game = finished_game(
        session_factory, moves=("g5g6",), initial_fen=stalemate_fen, status=GameStatus.FINISHED
    )

    stalemate_reply = await stalemate_service.answer(OWNER, stalemate_game, ReviewRequest(ReviewQuestion.SUMMARY))
    assert "продолжить разбор" not in stalemate_reply.text
    assert "грубых ошибок 1" in stalemate_reply.text
    assert len(stalemate_engine.analysed) == 1

    # Fivefold repetition occurs on Black's 8th move (ply 15, f6g8): preserves full move stack
    # and scores 0 cp after the move instead of reusing a non-zero candidate score.
    fivefold_moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 4
    rep_engine = FakeEngine(scores={"e7e5": 400, "f6g8": 400}, default=0)
    rep_service = ReviewService(session_factory, rep_engine, offline_settings)
    rep_game = finished_game(
        session_factory,
        moves=fivefold_moves,
        status=GameStatus.FINISHED,
        color=PlayerColor.BLACK,
    )

    rep_reply = await rep_service.answer(OWNER, rep_game, ReviewRequest(ReviewQuestion.SUMMARY))
    assert "продолжить разбор" not in rep_reply.text
    with session_scope(session_factory) as session:
        checkpoints = {cp.ply: cp for cp in AnalysisRepository(session).list_for_game(rep_game.id, OWNER)}
    assert len(checkpoints) == 8
    assert checkpoints[15].score_after == Score(centipawns=0)
    assert checkpoints[15].centipawn_loss == 400


async def test_partial_summary_names_worst_mistake_so_far_and_continue_returns_requested_question(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # Partial summary with a mistake surfaces it right away without promising a final verdict.
    engine = FakeEngine(scores={"d2d4": 250}, default=0, fail_after=2)
    service = ReviewService(session_factory, engine, offline_settings)
    game = finished_game(session_factory)

    partial_summary = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))
    assert "Пока самая серьёзная ошибка — ход 1" in partial_summary.text
    assert "Пока разобрал 1 из 2." in partial_summary.text
    assert "продолжить разбор" in partial_summary.text

    # In a full conversation, CONTINUE after an incomplete MAIN_MISTAKE or TURNING_POINT
    # returns the originally requested section rather than falling back to summary.
    conv_engine = FakeEngine(scores={"d2d4": 250}, default=0, fail_after=2)
    conversation = ConversationService(session_factory, conv_engine, offline_settings)
    game_main = finished_game(session_factory)
    state = ConversationState(game_id=game_main.id, revision=game_main.revision)

    asked_main = await conversation.handle(OWNER, "главная ошибка", context(1), state)
    assert "продолжить разбор" in asked_main.speech.text
    assert asked_main.state.review_question is ReviewQuestion.MAIN_MISTAKE

    conv_engine.fail_after = None
    continued_main = await conversation.handle(OWNER, "продолжить разбор", context(2), asked_main.state)
    assert "Главная ошибка —" in continued_main.speech.text
    assert continued_main.state.review_question is None

    # Same for TURNING_POINT.
    tp_engine = FakeEngine(scores={"d2d4": 250}, default=0, fail_after=2)
    tp_conversation = ConversationService(session_factory, tp_engine, offline_settings)
    game_tp = finished_game(session_factory)
    tp_state = ConversationState(game_id=game_tp.id, revision=game_tp.revision)

    asked_tp = await tp_conversation.handle(OWNER, "где перелом", context(3), tp_state)
    assert "продолжить разбор" in asked_tp.speech.text
    assert asked_tp.state.review_question is ReviewQuestion.TURNING_POINT

    tp_engine.fail_after = None
    continued_tp = await tp_conversation.handle(OWNER, "продолжить разбор", context(4), asked_tp.state)
    assert "Перелом —" in continued_tp.speech.text
    assert continued_tp.state.review_question is None


async def test_review_precomputer_finishes_incomplete_reviews_with_dedup_chunking_and_clean_stop(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 250}, default=0)
    precomputer = ReviewPrecomputer(
        session_factory,
        engine,
        offline_settings,
        max_queue_size=2,
        chunk_plies=2,
        busy_backoff_seconds=0.01,
    )
    precomputer.start()
    try:
        game = finished_game(session_factory, moves=LONG_QUIET_GAME, status=GameStatus.RESIGNED)

        # Deduplicates repeated schedules for the same (owner, game).
        assert precomputer.schedule(OWNER, game.id, game.revision) is True
        assert precomputer.schedule(OWNER, game.id, game.revision) is False

        for _ in range(200):
            with session_scope(session_factory) as session:
                count = len(AnalysisRepository(session).list_for_game(game.id, OWNER))
            if count == 18:
                break
            await asyncio.sleep(0.01)
        assert count == 18

        # Disabled flag refuses scheduling cleanly.
        disabled = ReviewPrecomputer(
            session_factory,
            engine,
            offline_settings.model_copy(update={"review_background_enabled": False}),
        )
        disabled.start()
        try:
            assert disabled.schedule(OWNER, game.id, game.revision) is False
        finally:
            await disabled.stop()

        # Queue overflow drops extra jobs without raising.
        blocked_precomputer = ReviewPrecomputer(session_factory, engine, offline_settings, max_queue_size=1)
        blocked_precomputer._running = True  # no worker loop consuming the queue
        g1 = finished_game(session_factory)
        g2 = finished_game(session_factory)
        assert blocked_precomputer.schedule(OWNER, g1.id, g1.revision) is True
        assert blocked_precomputer.schedule(OWNER, g2.id, g2.revision) is False
    finally:
        await precomputer.stop()


async def test_review_precomputer_coordinates_with_foreground_and_skips_test_traffic(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    started_bg = asyncio.Event()
    release_bg = asyncio.Event()
    bg_calls = 0

    class CoordinatedEngine(FakeEngine):
        async def analyse_review_background(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
            deadline: float | None = None,
        ) -> PositionAnalysis:
            nonlocal bg_calls
            bg_calls += 1
            started_bg.set()
            await release_bg.wait()
            return await self.analyse(board, search_time=search_time, candidates=candidates)

    engine = CoordinatedEngine(scores={"d2d4": 250}, default=0)
    precomputer = ReviewPrecomputer(session_factory, engine, offline_settings, chunk_plies=4)
    precomputer.start()
    try:
        game = finished_game(session_factory)
        assert precomputer.schedule(OWNER, game.id, game.revision) is True
        await asyncio.wait_for(started_bg.wait(), timeout=2.0)

        # Foreground review arrives while background is mid-ply on ply 0.
        # Foreground waits briefly for that single in-flight ply without cancelling it,
        # then reuses ply 0 and values only the remaining ply 2.
        service = ReviewService(session_factory, engine, offline_settings, precomputer=precomputer)

        async def release_soon() -> None:
            await asyncio.sleep(0.03)
            release_bg.set()

        releaser = asyncio.create_task(release_soon())
        reply = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))
        await releaser

        assert "продолжить разбор" not in reply.text
        # Background ran only ply 0 (2 searches: before + after) and paused before ply 2!
        assert bg_calls == 2
        with session_scope(session_factory) as session:
            assert [cp.ply for cp in AnalysisRepository(session).list_for_game(game.id, OWNER)] == [0, 2]
    finally:
        release_bg.set()
        await precomputer.stop()

    # ConversationService triggers precomputer on incomplete real traffic, NOT on test traffic.
    scheduled: list[tuple[str, str, int]] = []

    class SpyPrecomputer:
        def schedule(self, owner_key: str, game_id: str, expected_revision: int) -> bool:
            scheduled.append((owner_key, game_id, expected_revision))
            return True

        def begin_foreground(self, owner_key: str, game_id: str) -> None:
            pass

        def end_foreground(self, owner_key: str, game_id: str) -> None:
            pass

        def begin_ply(self, owner_key: str, game_id: str, ply: int) -> asyncio.Event | None:
            return None

        def end_ply(self, owner_key: str, game_id: str, ply: int) -> None:
            pass

    busy_engine = FakeEngine(analysis_error=EngineUnavailableError("busy"))
    conv = ConversationService(session_factory, busy_engine, offline_settings, review_precomputer=SpyPrecomputer())
    g = finished_game(session_factory)
    st = ConversationState(game_id=g.id, revision=g.revision)

    test_ctx = RequestContext("shell", "review", "t1", "t1".ljust(64, "0"), False, traffic_source="test")
    await conv.handle(OWNER, "разбери партию", test_ctx, st)
    assert scheduled == []

    real_ctx = RequestContext("shell", "review", "r1", "r1".ljust(64, "0"), False, traffic_source="real")
    await conv.handle(OWNER, "разбери партию", real_ctx, st)
    assert scheduled == [(OWNER, g.id, g.revision)]


async def test_review_precomputer_graceful_stop_waits_for_inflight_ply_without_cancellation(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    cancelled = False

    class SlowBgEngine(FakeEngine):
        async def analyse_review_background(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
            deadline: float | None = None,
        ) -> PositionAnalysis:
            nonlocal cancelled
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled = True
                raise
            return await self.analyse(board, search_time=search_time, candidates=candidates)

    engine = SlowBgEngine(scores={"d2d4": 250}, default=0)
    precomputer = ReviewPrecomputer(session_factory, engine, offline_settings)
    precomputer.start()
    game = finished_game(session_factory)
    assert precomputer.schedule(OWNER, game.id, game.revision) is True
    await asyncio.wait_for(started.wait(), timeout=2.0)

    stop_task = asyncio.create_task(precomputer.stop())
    await asyncio.sleep(0.03)
    assert not stop_task.done()
    assert not cancelled
    release.set()
    await asyncio.wait_for(stop_task, timeout=2.0)
    assert not cancelled
    assert precomputer.schedule(OWNER, game.id, game.revision) is False


async def test_review_precomputer_shielded_stop_queue_cap_and_nonblocking_backoff(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    cancelled = False

    class ShieldEngine(FakeEngine):
        async def analyse_review_background(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
            deadline: float | None = None,
        ) -> PositionAnalysis:
            nonlocal cancelled
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled = True
                raise
            return await self.analyse(board, search_time=search_time, candidates=candidates)

    engine = ShieldEngine(scores={"d2d4": 250}, default=0)
    precomputer = ReviewPrecomputer(session_factory, engine, offline_settings, max_queue_size=1)
    precomputer.start()
    g1 = finished_game(session_factory)
    g2 = finished_game(session_factory)

    # While g1 is actively running, max_queue_size=1 counts tracked keys (running + queued) and rejects g2.
    assert precomputer.schedule(OWNER, g1.id, g1.revision) is True
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert precomputer.schedule(OWNER, g2.id, g2.revision) is False

    # Cancelling a caller awaiting stop() must NOT cancel the active Stockfish search AND must
    # still wait for the worker task to finish before propagating CancelledError to lifespan cleanup.
    worker_task = precomputer._worker_task
    assert worker_task is not None
    stop_caller = asyncio.create_task(precomputer.stop())
    await asyncio.sleep(0.03)
    stop_caller.cancel()
    await asyncio.sleep(0.03)
    assert not stop_caller.done()
    assert not cancelled

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(stop_caller, timeout=2.0)
    assert not cancelled
    assert worker_task.done()
    assert precomputer._pending_keys == set()

    # Repeated begin_foreground/end_foreground for many distinct games retains zero state.
    for idx in range(100):
        precomputer.begin_foreground(OWNER, f"game-{idx}")
        precomputer.end_foreground(OWNER, f"game-{idx}")
    assert precomputer._foreground_counts == {}
    assert precomputer._active_jobs == {}

    # Non-blocking backoff: busy game A defers itself without blocking ready game B for busy_backoff_seconds.
    fail_once = [True]

    class FlakyForFirstGameEngine(FakeEngine):
        async def analyse_review_background(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
            deadline: float | None = None,
        ) -> PositionAnalysis:
            if fail_once[0]:
                fail_once[0] = False
                raise EngineUnavailableError("temporarily busy")
            return await self.analyse(board, search_time=search_time, candidates=candidates)

    backoff_pre = ReviewPrecomputer(
        session_factory,
        FlakyForFirstGameEngine(),
        offline_settings,
        max_queue_size=4,
        busy_backoff_seconds=2.0,
    )
    backoff_pre.start()
    try:
        ga = finished_game(session_factory)
        gb = finished_game(session_factory)
        assert backoff_pre.schedule(OWNER, ga.id, ga.revision) is True
        assert backoff_pre.schedule(OWNER, gb.id, gb.revision) is True
        # gb must finish quickly (~<0.3 s) even though ga is backed off for 2.0 s.
        for _ in range(50):
            with session_scope(session_factory) as session:
                b_done = len(AnalysisRepository(session).list_for_game(gb.id, OWNER))
            if b_done == 2:
                break
            await asyncio.sleep(0.01)
        assert b_done == 2
    finally:
        await backoff_pre.stop()


async def test_slow_background_and_concurrent_foreground_do_not_duplicate_plies(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    started_bg = asyncio.Event()
    release_bg = asyncio.Event()
    bg_calls = 0

    class SlowBackgroundEngine(FakeEngine):
        async def analyse_review_background(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
            deadline: float | None = None,
        ) -> PositionAnalysis:
            nonlocal bg_calls
            bg_calls += 1
            started_bg.set()
            await release_bg.wait()
            return await self.analyse(board, search_time=search_time, candidates=candidates)

    engine = SlowBackgroundEngine(scores={"d2d4": 250}, default=0)
    precomputer = ReviewPrecomputer(session_factory, engine, offline_settings)
    precomputer.start()
    try:
        game = finished_game(session_factory)
        assert precomputer.schedule(OWNER, game.id, game.revision) is True
        await asyncio.wait_for(started_bg.wait(), timeout=2.0)

        # Foreground arrives with tiny wait budget: waits ONCE on ply 0, times out without
        # duplicating ply 0, and requests continuation. Once background finishes ply 0, it
        # MUST persist ply 0 AND re-enqueue to finish ply 2 automatically without a 3rd request.
        service = ReviewService(session_factory, engine, offline_settings, precomputer=precomputer)
        from yura_chess.application import review_service as rs_mod

        orig_wait = rs_mod._FOREGROUND_WAIT_LIMIT_SECONDS
        rs_mod._FOREGROUND_WAIT_LIMIT_SECONDS = 0.02
        try:
            partial = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.SUMMARY))
        finally:
            rs_mod._FOREGROUND_WAIT_LIMIT_SECONDS = orig_wait
        assert "продолжить разбор" in partial.text
        release_bg.set()
        for _ in range(100):
            with session_scope(session_factory) as session:
                saved_plies = [cp.ply for cp in AnalysisRepository(session).list_for_game(game.id, OWNER)]
            if saved_plies == [0, 2]:
                break
            await asyncio.sleep(0.01)
        assert saved_plies == [0, 2]
        # Background valued ply 0 (2 calls) + ply 2 (2 calls) = 4 total, with zero wasted/discarded work.
        assert bg_calls == 4
    finally:
        release_bg.set()
        await precomputer.stop()

    # Two concurrent foreground reviews on the same game share ply 0 rather than running it twice.
    fg_started = asyncio.Event()
    fg_release = asyncio.Event()

    class CoordinatedFgEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            if not fg_started.is_set():
                fg_started.set()
                await fg_release.wait()
            return await super().analyse(board, search_time=search_time, candidates=candidates)

    fg_engine = CoordinatedFgEngine(scores={"d2d4": 250}, default=0)
    fg_pre = ReviewPrecomputer(session_factory, fg_engine, offline_settings)
    fg_service = ReviewService(session_factory, fg_engine, offline_settings, precomputer=fg_pre)
    fg_game = finished_game(session_factory)

    t1 = asyncio.create_task(fg_service.answer(OWNER, fg_game, ReviewRequest(ReviewQuestion.SUMMARY)))
    await asyncio.wait_for(fg_started.wait(), timeout=2.0)
    t2 = asyncio.create_task(fg_service.answer(OWNER, fg_game, ReviewRequest(ReviewQuestion.SUMMARY)))
    await asyncio.sleep(0.03)
    fg_release.set()
    r1, r2 = await asyncio.gather(t1, t2)
    assert "продолжить разбор" not in r1.text
    assert "продолжить разбор" not in r2.text
    # 4 valuation searches by t1 + at most 1 _better_move lookup by t2 (which reused DB checkpoints),
    # never 8 duplicate valuation searches.
    assert len(fg_engine.analysed) <= 5


async def test_pure_dictation_continue_skips_analysis_and_repeat_or_next_preserves_question(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # 1) Pure dictation on a long game resumes page 1 on the VERY FIRST CONTINUE with 0 engine calls.
    engine = FakeEngine()
    service = ReviewService(session_factory, engine, offline_settings)
    long_game = finished_game(session_factory, moves=LONG_QUIET_GAME, status=GameStatus.RESIGNED)
    service.dictate(OWNER, long_game, step=0)
    service.dictate(OWNER, long_game, step=1)

    resumed = await service.answer(OWNER, long_game, ReviewRequest(ReviewQuestion.CONTINUE))
    assert "Ход 4" in resumed.text
    assert engine.analysed == []

    # 2) MAIN_MISTAKE incomplete -> «повтори ответ» (REPEAT_SLOW) -> CONTINUE returns MAIN_MISTAKE;
    # and «дальше» during incomplete analysis continues analysis instead of jumping to dictation.
    conv_engine = FakeEngine(scores={"d2d4": 250}, default=0, fail_after=2)
    conv = ConversationService(session_factory, conv_engine, offline_settings)
    g1 = finished_game(session_factory)
    st1 = ConversationState(game_id=g1.id, revision=g1.revision)

    asked = await conv.handle(OWNER, "главная ошибка", context(1), st1)
    assert "продолжить разбор" in asked.speech.text
    assert asked.state.review_question is ReviewQuestion.MAIN_MISTAKE
    assert asked.state.review_game_id == g1.id

    repeated = await conv.handle(OWNER, "повтори ответ", context(2), asked.state)
    assert repeated.state.reviewing is True
    assert repeated.state.review_question is ReviewQuestion.MAIN_MISTAKE
    assert repeated.state.review_game_id == g1.id

    conv_engine.fail_after = None
    continued = await conv.handle(OWNER, "дальше", context(3), repeated.state)
    assert "Главная ошибка —" in continued.speech.text
    assert "Ход 4" not in continued.speech.text
    assert continued.state.review_question is None

    # 3) Brand-new session (empty ConversationState) after incomplete MAIN_MISTAKE still resumes MAIN_MISTAKE
    # via durable DB cursor (MISTAKES, page=1), and switching question updates the cursor.
    fresh_engine = FakeEngine(scores={"d2d4": 250}, default=0, fail_after=2)
    fresh_service = ReviewService(session_factory, fresh_engine, offline_settings)
    g2 = finished_game(session_factory)
    await fresh_service.answer(OWNER, g2, ReviewRequest(ReviewQuestion.MAIN_MISTAKE))
    fresh_engine.fail_after = None
    new_session_reply = await fresh_service.answer(OWNER, g2, ReviewRequest(ReviewQuestion.CONTINUE))
    assert "Главная ошибка —" in new_session_reply.text

    # Switching to TURNING_POINT on a completed review updates the stored cursor too.
    await fresh_service.answer(OWNER, g2, ReviewRequest(ReviewQuestion.TURNING_POINT))
    after_switch = await fresh_service.answer(OWNER, g2, ReviewRequest(ReviewQuestion.CONTINUE))
    assert "Перелом —" in after_switch.text


async def test_alice_session_state_binds_review_question_to_reviewed_game_and_branch_updates_user_state(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    from yura_chess.adapters.alice.models import AliceRequest, Meta, Request, State, User
    from yura_chess.adapters.alice.models import Session as AliceSession
    from yura_chess.adapters.alice.webhook import _compose, _conversation_state

    g_a = finished_game(session_factory)
    g_b_finished = finished_game(session_factory)
    with session_scope(session_factory) as session:
        g_b_active = GameRepository(session).create_game(OWNER, PlayerColor.WHITE)

    def make_req(user_gid: str, session_state: dict[str, object]) -> AliceRequest:
        return AliceRequest(
            meta=Meta(),
            session=AliceSession(
                message_id=2,
                session_id="s1",
                skill_id="skill-1",
                new=False,
                user=User(user_id="u1"),
            ),
            request=Request(command="продолжить разбор", original_utterance="продолжить разбор"),
            state=State(user={"game_id": user_gid}, session=session_state),
            version="1.0",
        )

    # Case 1: session reviewed A (main_mistake), user.game_id is finished B -> state keeps B as game_id,
    # but review_game_id stays A so A's question does NOT leak onto B!
    st_cross = _conversation_state(
        make_req(g_b_finished.id, {"game_id": g_a.id, "reviewing": True, "review_question": "main_mistake"}),
        offline_settings.identity_salt,
    )
    assert st_cross.game_id == g_b_finished.id
    assert st_cross.review_game_id == g_a.id
    conv = ConversationService(session_factory, FakeEngine(scores={"d2d4": 250}, default=0), offline_settings)
    reply_b = await conv.handle(OWNER, "продолжить разбор", context(10), st_cross)
    # B had no stored question of its own -> falls back to SUMMARY (not A's MAIN_MISTAKE).
    assert "Вы проиграли." in reply_b.speech.text

    # Case 2: session reviewed A (main_mistake), user.game_id is active B -> _reviewable picks A,
    # and review_game_id == A matches so A's MAIN_MISTAKE is preserved!
    engine_a = FakeEngine(scores={"d2d4": 250}, default=0, fail_after=2)
    conv_a = ConversationService(session_factory, engine_a, offline_settings)
    asked_a = await conv_a.handle(
        OWNER, "главная ошибка", context(11), ConversationState(game_id=g_a.id, revision=g_a.revision)
    )
    assert asked_a.state.review_game_id == g_a.id
    engine_a.fail_after = None
    st_active = _conversation_state(
        make_req(
            g_b_active.id,
            {
                "game_id": g_a.id,
                "reviewing": True,
                "review_question": "main_mistake",
                "review_game_id": g_a.id,
            },
        ),
        offline_settings.identity_salt,
    )
    reply_a = await conv_a.handle(OWNER, "продолжить разбор", context(12), st_active)
    assert "Главная ошибка —" in reply_a.speech.text

    # Case 3: confirming training branch returns user_state_update pointing at the new branch game.
    branch_conv = ConversationService(session_factory, FakeEngine(scores={"d2d4": 250}, default=0), offline_settings)
    asked_branch = await branch_conv.handle(
        OWNER, "сыграть эту позицию заново", context(20), ConversationState(game_id=g_a.id, revision=g_a.revision)
    )
    confirmed_branch = await branch_conv.handle(OWNER, "да", context(21), asked_branch.state)
    assert confirmed_branch.turn is not None
    assert confirmed_branch.turn.game_id != g_a.id
    alice_resp = _compose(make_req(g_a.id, {}), confirmed_branch, offline_settings.identity_salt)
    assert alice_resp.user_state_update is not None
    assert alice_resp.user_state_update.game_id == confirmed_branch.turn.game_id
