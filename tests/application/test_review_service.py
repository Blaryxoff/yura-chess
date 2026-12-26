"""Reviewing a finished game — against a real MariaDB, never a real engine."""

from __future__ import annotations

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
from yura_chess.application.review_service import PLIES_PER_REQUEST, ReviewService
from yura_chess.domain.analysis import MoveCandidate, PositionAnalysis, Score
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
) -> GameState:
    """Create the exact finished game a review test needs."""
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        state = repository.create_game(OWNER, color)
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
    # Sixteen quiet knight moves, so the player owns eight plies to value.
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 4
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=moves, status=GameStatus.RESIGNED)

    partial = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    assert "продолжить разбор" in partial.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(game.id, OWNER)) == PLIES_PER_REQUEST

    complete = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.CONTINUE))

    assert "продолжить разбор" not in complete.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(game.id, OWNER)) == 8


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
    moves = ("g1f3", "g8f6", "f3g1", "f6g8") * 4
    service = ReviewService(session_factory, FakeEngine(), offline_settings)
    game = finished_game(session_factory, moves=moves, status=GameStatus.RESIGNED)
    partial = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.MISTAKE_COUNT))
    assert "продолжить разбор" in partial.text
    service.dictate(OWNER, game, step=0)

    continued = await service.answer(OWNER, game, ReviewRequest(ReviewQuestion.CONTINUE))

    assert "продолжить разбор" not in continued.text
    with session_scope(session_factory) as session:
        assert len(AnalysisRepository(session).list_for_game(game.id, OWNER)) == 8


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

    # Worst-case 0.98/0.98/0.98/1.65s timings must never launch a late 4th search past 4.5 s.
    durations = iter((0.98, 0.98, 0.98, 1.65))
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
    fools = finished_game(session_factory)
    bounded = await variable_service.answer(OWNER, fools, ReviewRequest(ReviewQuestion.SUMMARY), deadline=4.5)
    assert clock[0] < 4.5
    assert "продолжить разбор" in bounded.text
    assert len(variable_engine.analysed) <= 3

    # When the caller's remaining budget is already too small, even the first ply does not start.
    late_engine = FakeEngine(scores={"d2d4": 250}, default=0)
    late_service = ReviewService(session_factory, late_engine, offline_settings)
    fools_late = finished_game(session_factory)
    clock[0] = 3.0
    too_late = await late_service.answer(OWNER, fools_late, ReviewRequest(ReviewQuestion.SUMMARY), deadline=4.5)
    assert late_engine.analysed == []
    assert "Пока не удалось оценить ни одного хода" in too_late.text

    # With 0.37 s already elapsed and 1.45 s per search, the first ply completes and persists progress.
    clock[0] = 0.37
    slow_ply_durations = iter((1.45, 1.45, 1.45))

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

    # Asking MISTAKE_COUNT after dictation leaves MOVES, so CONTINUE shows the finished analysis.
    clock[0] = 0.0
    step_durations = iter((1.2, 1.2, 0.1, 0.1))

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
    assert "Вы проиграли." in finished_reply.text
