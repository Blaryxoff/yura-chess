"""Coaching answers, hints and checkpoints — always against a real MariaDB, never a real engine."""

from __future__ import annotations

import chess
import pytest
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.adapters.alice.models import TTS_LIMIT
from yura_chess.application.command_router import CommandKind, TrainingQuestion, TrainingRequest, route
from yura_chess.application.conversation import ConversationService, ConversationState
from yura_chess.application.game_service import RequestContext
from yura_chess.application.training_service import TrainingService
from yura_chess.domain.analysis import MoveCandidate, PositionAnalysis, Score
from yura_chess.domain.game import GameMode, GameStatus, PlayerColor
from yura_chess.engine.stockfish import EngineSearchTimeoutError, EngineUnavailableError
from yura_chess.settings import Settings
from yura_chess.storage.analysis_repository import AnalysisRepository
from yura_chess.storage.database import session_scope
from yura_chess.storage.game_repository import GameRepository
from yura_chess.voice.move_resolver import resolve
from yura_chess.voice.normalizer import normalize

pytestmark = pytest.mark.anyio

OWNER = "t" * 64


class FakeEngine:
    """Plays the first legal move and values positions from a fixed score table."""

    def __init__(
        self,
        scores: dict[str, int | Score] | None = None,
        analysis_error: Exception | None = None,
        default: int = 0,
    ) -> None:
        self.scores = scores or {}
        self.analysis_error = analysis_error
        self.default = default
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
    value = f"t{message_id}"
    return RequestContext("shell", "training", value, value.ljust(64, "0"), new)


def start_training_game(
    session_factory: sessionmaker[Session],
    moves: tuple[str, ...] = (),
    *,
    initial_fen: str = chess.STARTING_FEN,
    player_color: PlayerColor = PlayerColor.WHITE,
) -> str:
    """Create a training game directly, so the tests choose the exact position."""
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        state = repository.create_game(OWNER, player_color, mode=GameMode.TRAINING, initial_fen=initial_fen)
        if moves:
            state = repository.append_moves(state.id, OWNER, state.revision, moves)
        return state.id


def load(session_factory: sessionmaker[Session], game_id: str):  # noqa: ANN201 - GameState
    with session_scope(session_factory) as session:
        return GameRepository(session).load(game_id, OWNER)


async def test_trainer_is_switched_on_only_by_an_explicit_command(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    started = await conversation.handle(OWNER, "", context(1))
    assert load(session_factory, started.state.game_id or "").mode is GameMode.GAME

    reply = await conversation.handle(OWNER, "включи режим тренера", context(2), started.state)

    assert "тренера" in reply.speech.text
    assert "Чтобы снова играть без подсказок" in reply.speech.text
    assert "честная партия" not in reply.speech.text
    assert load(session_factory, started.state.game_id or "").mode is GameMode.TRAINING


@pytest.mark.parametrize("utterance", ["выключи режим тренера", "отключи режим тренера"])
async def test_disabling_the_trainer_turns_it_off_rather_than_on(
    utterance: str,
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    conversation = ConversationService(session_factory, FakeEngine(), offline_settings)
    started = await conversation.handle(OWNER, "", context(1))
    enabled = await conversation.handle(OWNER, "включи режим тренера", context(2), started.state)
    assert load(session_factory, started.state.game_id or "").mode is GameMode.TRAINING

    reply = await conversation.handle(OWNER, utterance, context(3), enabled.state)

    assert "тренера" in reply.speech.text
    assert load(session_factory, started.state.game_id or "").mode is GameMode.GAME


async def test_advice_in_an_honest_game_offers_the_trainer_without_answering(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"e2e4": 120})
    conversation = ConversationService(session_factory, engine, offline_settings)
    started = await conversation.handle(OWNER, "", context(1))

    reply = await conversation.handle(OWNER, "дай подсказку", context(2), started.state)

    assert "Включить режим тренера" in reply.speech.text
    assert "e2e4" not in reply.speech.text
    assert engine.analysed == []
    assert load(session_factory, started.state.game_id or "").mode is GameMode.GAME


@pytest.mark.parametrize(
    "utterance",
    [
        "дай подсказку",
        "хорошие ходы",
        "чем ты угрожаешь",
        "оцени позицию",
        "назови оценку числом",
        "что будет если я сыграю конь эф три",
        "где я ошибся",
        "почему ты так сходил",
    ],
)
async def test_no_coaching_question_reaches_the_engine_before_consent(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    utterance: str,
) -> None:
    engine = FakeEngine(scores={"e2e4": 120})
    conversation = ConversationService(session_factory, engine, offline_settings)
    started = await conversation.handle(OWNER, "", context(1))

    reply = await conversation.handle(OWNER, utterance, context(2), started.state)

    assert "Включить режим тренера" in reply.speech.text
    assert "Его можно выключить в любой момент" in reply.speech.text
    assert "честная партия" not in reply.speech.text
    assert engine.analysed == []


async def test_saying_yes_turns_the_trainer_on_and_answers_the_question_at_once(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"e2e4": 120})
    conversation = ConversationService(session_factory, engine, offline_settings)
    started = await conversation.handle(OWNER, "", context(1))
    offered = await conversation.handle(OWNER, "хорошие ходы", context(2), started.state)

    answered = await conversation.handle(OWNER, "да", context(3), offered.state)

    assert answered.speech.text.startswith("Включаю режим тренера. ")
    assert len(answered.speech.text) > len("Включаю режим тренера. ")
    assert len(answered.speech.spoken()) <= TTS_LIMIT
    assert engine.analysed != []
    assert load(session_factory, started.state.game_id or "").mode is GameMode.TRAINING


async def test_an_exhausted_engine_still_turns_the_trainer_on_and_apologises(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    """Consent is honoured even when the analysis behind the answer cannot run."""
    engine = FakeEngine(analysis_error=EngineUnavailableError("no worker"))
    conversation = ConversationService(session_factory, engine, offline_settings)
    started = await conversation.handle(OWNER, "", context(1))
    offered = await conversation.handle(OWNER, "хорошие ходы", context(2), started.state)

    answered = await conversation.handle(OWNER, "да", context(3), offered.state)

    assert answered.speech.text.startswith("Включаю режим тренера. ")
    assert load(session_factory, started.state.game_id or "").mode is GameMode.TRAINING
    assert load(session_factory, started.state.game_id or "").moves == ()


async def test_saying_no_leaves_the_game_honest_and_asks_nothing_of_the_engine(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"e2e4": 120})
    conversation = ConversationService(session_factory, engine, offline_settings)
    started = await conversation.handle(OWNER, "", context(1))
    offered = await conversation.handle(OWNER, "хорошие ходы", context(2), started.state)

    declined = await conversation.handle(OWNER, "нет", context(3), offered.state)

    assert declined.speech.text == "Хорошо. Продолжаем без подсказок."
    assert engine.analysed == []
    assert load(session_factory, started.state.game_id or "").mode is GameMode.GAME


async def test_a_question_in_a_training_game_is_answered_without_a_confirmation_step(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"e2e4": 120})
    conversation = ConversationService(session_factory, engine, offline_settings)
    started = await conversation.handle(OWNER, "", context(1))
    await conversation.handle(OWNER, "включи режим тренера", context(2), started.state)

    reply = await conversation.handle(OWNER, "хорошие ходы", context(3), started.state)

    assert "Включить режим тренера" not in reply.speech.text
    assert engine.analysed != []


async def test_evaluation_is_verbal_first_and_numeric_on_request(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(default=180)
    service = TrainingService(session_factory, engine, offline_settings)
    game = load(session_factory, start_training_game(session_factory))

    verbal = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.EVALUATION), context(1))
    numeric = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.EVALUATION_NUMBER), context(2))

    assert "заметный перевес" in verbal.text
    assert "1.8" in numeric.text


async def test_candidates_name_at_most_three_moves_and_change_nothing(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    game_id = start_training_game(session_factory)
    game = load(session_factory, game_id)

    reply = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.CANDIDATES), context(1))

    assert reply.text.startswith("Начну с лучшего хода. ")
    listed = reply.text.removeprefix("Начну с лучшего хода. ")
    assert listed.count(",") == 2
    after = load(session_factory, game_id)
    assert (after.moves, after.revision, after.pending_engine_turn) == (game.moves, game.revision, None)


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        ("что будет если я сыграю конь эф три", "конь эф три"),
        ("что будет, если я сыграю коня эф три", "коня эф три"),
        ("что будет, если я пойду пешка е два е четыре", "пешка е два е четыре"),
        ("стоит ли играть конь эф три", "конь эф три"),
    ],
)
def test_a_preview_question_keeps_only_the_move_it_asks_about(utterance: str, expected: str) -> None:
    routed = route(utterance, chess.Board())

    assert routed.kind is CommandKind.TRAINING
    assert routed.training is not None
    assert routed.training.question is TrainingQuestion.PREVIEW
    assert routed.training.move_text == expected


async def test_preview_analyses_a_suggested_move_without_playing_it(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(default=-40), offline_settings)
    game_id = start_training_game(session_factory)
    game = load(session_factory, game_id)

    reply = await service.answer(
        OWNER,
        game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="конь эф три"),
        context(1),
    )

    assert "Ход я не делаю" in reply.text
    assert load(session_factory, game_id).moves == ()


async def test_preview_waits_until_the_engine_has_answered(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    game_id = start_training_game(session_factory)
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        game = repository.load(game_id, OWNER)
        game = repository.begin_engine_turn(game.id, OWNER, game.revision, "e2e4", "pending")

    reply = await service.answer(
        OWNER,
        game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="конь эф три"),
        context(1),
    )

    assert "сначала" in reply.text.lower() or "мой ход" in reply.text.lower()


async def test_mode_cannot_change_during_a_pending_engine_turn(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    game_id = start_training_game(session_factory)
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        game = repository.load(game_id, OWNER)
        game = repository.begin_engine_turn(game.id, OWNER, game.revision, "e2e4", "pending")

    reply = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.DISABLE), context(1))

    assert "сначала" in reply.text.lower() or "мой ход" in reply.text.lower()
    assert load(session_factory, game_id).mode is GameMode.TRAINING


async def test_preview_of_an_impossible_move_uses_the_existing_explainer(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    game = load(session_factory, start_training_game(session_factory))

    reply = await service.answer(
        OWNER,
        game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="пешка е два е пять"),
        context(1),
    )

    assert "Ход я не делаю" not in reply.text
    assert reply.text


async def test_the_engine_move_is_explained_with_one_concrete_purpose(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    # 1. e4 e5 2. Bc4 Nc6 3. Qh5, and Black is threatened with mate on f7.
    game_id = start_training_game(session_factory, ("e2e4", "e7e5", "b1c3", "b8c6"))
    game = load(session_factory, game_id)

    reply = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.WHY_MOVE), context(1))

    assert reply.text.startswith("Мой ход")
    assert load(session_factory, game_id).revision == game.revision


async def test_a_threat_is_named_only_when_the_free_move_would_win_material(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    quiet = TrainingService(session_factory, FakeEngine(), offline_settings)
    game = load(session_factory, start_training_game(session_factory, ("e2e4", "e7e5")))

    reply = await quiet.answer(OWNER, game, TrainingRequest(TrainingQuestion.THREAT), context(1))

    assert "Ясной угрозы сейчас нет." == reply.text


async def test_threat_waits_until_the_engine_has_answered(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    game_id = start_training_game(session_factory)
    with session_scope(session_factory) as session:
        repository = GameRepository(session)
        game = repository.load(game_id, OWNER)
        game = repository.begin_engine_turn(game.id, OWNER, game.revision, "e2e4", "pending")

    reply = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.THREAT), context(1))

    assert "сначала" in reply.text.lower() or "мой ход" in reply.text.lower()


async def test_hint_climbs_one_stage_per_request_and_repeats_on_replay(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(scores={"e2e4": 90}), offline_settings)
    game_id = start_training_game(session_factory)
    hint = TrainingRequest(TrainingQuestion.HINT)

    texts = []
    for message_id in range(1, 6):
        game = load(session_factory, game_id)
        texts.append((await service.answer(OWNER, game, hint, context(message_id))).text)
    replayed = await service.answer(OWNER, load(session_factory, game_id), hint, context(5))

    assert load(session_factory, game_id).hint_stage == 4
    assert "улучшите позицию одной из фигур" in texts[0]
    assert "ходит пешка" in texts[1]
    assert "ход на e4" in texts[2]
    assert "e2 e4" in texts[3]
    assert replayed.text == texts[4]


async def test_a_training_move_is_valued_before_the_engine_answers(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # The best move is worth far more than the one the player will make.
    engine = FakeEngine(scores={"d2d4": 200, "a2a3": -100})
    conversation = ConversationService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)
    state = ConversationState(game_id=game_id)

    await conversation.handle(OWNER, "пешка а два а три", context(1), state)

    with session_scope(session_factory) as session:
        checkpoint = AnalysisRepository(session).find(game_id, OWNER, 0)
    assert checkpoint is not None
    assert checkpoint.centipawn_loss == 200

    # The same delivery again values the move once, with the same verdict.
    await conversation.handle(OWNER, "пешка а два а три", context(1), state)

    with session_scope(session_factory) as session:
        stored = AnalysisRepository(session).list_for_game(game_id, OWNER)
    assert [entry.centipawn_loss for entry in stored] == [200]
    assert load(session_factory, game_id).moves[0] == "a2a3"


async def test_where_i_went_wrong_reports_the_last_significant_loss(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 200, "a2a3": -100})
    conversation = ConversationService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)

    moved = await conversation.handle(OWNER, "пешка а два а три", context(1), ConversationState(game_id=game_id))
    asked = await conversation.handle(OWNER, "где я ошибся", context(2), moved.state)

    assert "Внимание" in moved.speech.text
    assert "a2" in asked.speech.text
    assert "2.0 пешки" in asked.speech.text


async def test_keeping_the_move_leaves_the_game_alone_and_taking_it_back_undoes_it(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 200, "a2a3": -100})
    conversation = ConversationService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)

    moved = await conversation.handle(OWNER, "пешка а два а три", context(1), ConversationState(game_id=game_id))
    kept = await conversation.handle(OWNER, "оставить мой ход", context(2), moved.state)
    assert load(session_factory, game_id).moves[0] == "a2a3"

    await conversation.handle(OWNER, "вернуть ход", context(3), kept.state)
    assert load(session_factory, game_id).moves == ()


async def test_a_taken_back_move_is_no_longer_reported_as_a_mistake(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(scores={"d2d4": 200, "a2a3": -100})
    conversation = ConversationService(session_factory, engine, offline_settings)
    service = TrainingService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)

    moved = await conversation.handle(OWNER, "пешка а два а три", context(1), ConversationState(game_id=game_id))
    await conversation.handle(OWNER, "вернуть ход", context(2), moved.state)

    assert service.last_mistake(OWNER, load(session_factory, game_id)) is None


@pytest.mark.parametrize("error", [EngineUnavailableError("busy"), EngineSearchTimeoutError("slow")])
async def test_a_busy_engine_answers_honestly_and_leaves_the_game_untouched(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
    error: Exception,
) -> None:
    service = TrainingService(session_factory, FakeEngine(analysis_error=error), offline_settings)
    game_id = start_training_game(session_factory)
    game = load(session_factory, game_id)

    reply = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.EVALUATION), context(1))

    assert "Партия не изменилась" in reply.text
    after = load(session_factory, game_id)
    assert (after.moves, after.revision, after.hint_stage) == (game.moves, game.revision, game.hint_stage)


async def test_a_move_still_plays_when_the_analysis_fails(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    engine = FakeEngine(analysis_error=EngineUnavailableError("busy"))
    conversation = ConversationService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)

    reply = await conversation.handle(OWNER, "пешка е два е четыре", context(1), ConversationState(game_id=game_id))

    assert reply.turn is not None
    assert load(session_factory, game_id).moves[0] == "e2e4"
    with session_scope(session_factory) as session:
        assert AnalysisRepository(session).find(game_id, OWNER, 0) is None


@pytest.mark.parametrize(
    ("centipawns", "expected"),
    [
        (0, "Оценка позиции — ноль."),
        (-2, "Оценка позиции — примерно ноль."),
        (2, "Оценка позиции — примерно ноль."),
    ],
)
async def test_numeric_evaluation_avoids_minus_zero_for_equal_scores(
    centipawns: int,
    expected: str,
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    service = TrainingService(session_factory, FakeEngine(default=centipawns), offline_settings)
    game = load(session_factory, start_training_game(session_factory))

    reply = await service.answer(OWNER, game, TrainingRequest(TrainingQuestion.EVALUATION_NUMBER), context(1))

    assert reply.text == expected
    assert "0.0" not in reply.text


async def test_mate_blunder_warning_and_where_wrong_name_forced_mate(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # White plays a blunder that allows mate in 2 (from Black's POV after the move, Score(mate=2)).
    engine = FakeEngine(scores={"d2d4": Score(centipawns=100), "e7e5": Score(mate_in=2)}, default=0)
    conversation = ConversationService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)

    moved = await conversation.handle(OWNER, "пешка а два а три", context(1), ConversationState(game_id=game_id))
    asked = await conversation.handle(OWNER, "где я ошибся", context(2), moved.state)

    assert "форсированный мат" in moved.speech.text
    assert "Можете сказать «вернуть ход» или играть дальше." in moved.speech.text
    assert "оставить мой ход" not in moved.speech.text
    assert "100." not in moved.speech.text
    assert "форсированный мат" in asked.speech.text
    assert "100." not in asked.speech.text


async def test_preview_clarification_returns_full_preview_questions_and_names_promotions(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    rooks_fen = "4k3/8/8/8/8/8/4K3/R6R w - - 0 1"
    service = TrainingService(session_factory, FakeEngine(), offline_settings)
    rooks_game = load(session_factory, start_training_game(session_factory, initial_fen=rooks_fen))

    ambiguous = await service.answer(
        OWNER,
        rooks_game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="ладья дэ один"),
        context(1),
    )

    assert "что будет, если я сыграю a1 d1" in ambiguous.text
    assert "h1 d1" in ambiguous.text
    rooks_board = chess.Board(rooks_fen)
    for phrase, expected_uci in (
        ("что будет если я сыграю а один дэ один", "a1d1"),
        ("что будет если я сыграю аш один дэ один", "h1d1"),
    ):
        routed_back = route(phrase, rooks_board)
        assert routed_back.kind is CommandKind.TRAINING
        assert routed_back.training is not None
        assert routed_back.training.question is TrainingQuestion.PREVIEW
        assert resolve(normalize(routed_back.training.move_text), rooks_board).move == expected_uci

    promo_fen = "k7/4P3/8/8/8/8/8/4K3 w - - 0 1"
    promo_game = load(session_factory, start_training_game(session_factory, initial_fen=promo_fen))

    promo = await service.answer(
        OWNER,
        promo_game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="пешка е восемь"),
        context(2),
    )

    assert "пешка может превратиться в ферзя, ладью, слона или коня" in promo.text
    assert "что будет, если я сыграю e7 e8 с превращением в" in promo.text
    promo_board = chess.Board(promo_fen)
    for piece_word, suffix in (("ферзя", "q"), ("ладью", "r"), ("слона", "b"), ("коня", "n")):
        routed_promo = route(f"что будет если я сыграю е семь е восемь с превращением в {piece_word}", promo_board)
        assert routed_promo.training is not None
        assert resolve(normalize(routed_promo.training.move_text), promo_board).move == f"e7e8{suffix}"

    # Two pawns promoting on the same square must name both source squares instead of slicing candidates.
    multi_promo_fen = "3r3k/2P1P3/8/8/8/8/8/4K3 w - - 0 1"
    multi_promo_game = load(session_factory, start_training_game(session_factory, initial_fen=multi_promo_fen))
    multi_promo = await service.answer(
        OWNER,
        multi_promo_game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="пешка дэ восемь"),
        context(3),
    )
    assert "c7 и e7" in multi_promo.text
    assert "что будет, если я сыграю" in multi_promo.text


async def test_preview_detects_fivefold_repetition_without_calling_engine(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    cycle = ("g1f3", "g8f6", "f3g1", "f6g8")
    moves = cycle * 3 + ("g1f3", "g8f6", "f3g1")
    engine = FakeEngine(analysis_error=EngineUnavailableError("busy"))
    service = TrainingService(session_factory, engine, offline_settings)
    game = load(session_factory, start_training_game(session_factory, moves, player_color=PlayerColor.BLACK))

    reply = await service.answer(
        OWNER,
        game,
        TrainingRequest(TrainingQuestion.PREVIEW, move_text="конь эф шесть жэ восемь"),
        context(1),
    )

    assert engine.analysed == []
    assert "Ход я не делаю" in reply.text
    assert "вничью" in reply.text


async def test_promotion_hint_and_why_last_move_use_clean_russian_wording(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    promo_fen = "8/P3k3/8/8/8/8/8/4K3 w - - 0 1"
    service = TrainingService(session_factory, FakeEngine(scores={"a7a8q": 900}), offline_settings)
    game_id = start_training_game(session_factory, initial_fen=promo_fen)

    hint = await service.answer(
        OWNER, load(session_factory, game_id), TrainingRequest(TrainingQuestion.HINT), context(1)
    )
    assert "здесь можно превратить пешку" in hint.text
    assert "превращение пешки" not in hint.text

    black_promo_fen = "4k3/8/8/8/8/8/p7/4K3 b - - 0 1"
    after_promo = load(
        session_factory,
        start_training_game(session_factory, ("a2a1q",), initial_fen=black_promo_fen),
    )
    why = await service.answer(OWNER, after_promo, TrainingRequest(TrainingQuestion.WHY_MOVE), context(2))
    assert "превратилась в ферзя" in why.text
    assert "Пешка превращается в фигуру" not in why.text
    assert "Шах. Он объявляет шах" not in why.text

    quiet_promo_fen = "4k3/8/8/8/8/8/p3K3/8 b - - 0 1"
    after_quiet_promo = load(
        session_factory,
        start_training_game(session_factory, ("a2a1q",), initial_fen=quiet_promo_fen),
    )
    why_quiet = await service.answer(OWNER, after_quiet_promo, TrainingRequest(TrainingQuestion.WHY_MOVE), context(3))
    assert why_quiet.text == "Моя пешка пошла с a2 на a1 и превратилась в ферзя."

    capture_check_promo_fen = "4k3/8/8/8/8/8/1p6/R3K3 b - - 0 1"
    after_capture_promo = load(
        session_factory,
        start_training_game(session_factory, ("b2a1q",), initial_fen=capture_check_promo_fen),
    )
    why_capture = await service.answer(
        OWNER, after_capture_promo, TrainingRequest(TrainingQuestion.WHY_MOVE), context(4)
    )
    assert "ладью" in why_capture.text
    assert "ферзя" in why_capture.text
    assert why_capture.text.count("Шах") == 1


async def test_observe_player_move_handles_alternative_mate_in_one_and_stalemate_without_terminal_search(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    # Four mates in one exist; MultiPV=1 engine reports only g6h5#, player delivers g6g7#.
    mate_fen = "7k/5K2/6Q1/8/8/8/8/8 w - - 0 1"

    class SinglePvTerminalEngine(FakeEngine):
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
            best = "g6h5" if board.fen() == mate_fen else next(iter(board.legal_moves)).uci()
            return PositionAnalysis(
                fen=board.fen(),
                side_to_move=side,
                depth=12,
                candidates=(MoveCandidate(move=best, score=Score(mate_in=1)),),
            )

    engine = SinglePvTerminalEngine()
    service = TrainingService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory, initial_fen=mate_fen)
    with session_scope(session_factory) as session:
        state = GameRepository(session).append_moves(
            game_id, OWNER, expected_revision=1, moves=("g6g7",), status=GameStatus.FINISHED
        )

    await service.observe_player_move(OWNER, state, 0, "g6g7")

    with session_scope(session_factory) as session:
        stored = AnalysisRepository(session).find(game_id, OWNER, 0)
    assert stored is not None
    assert stored.centipawn_loss == 0
    assert stored.score_after == Score(mate_in=1)
    assert len(engine.analysed) == 1

    # Stalemating from a winning position scores 0 cp after the move -> blunder.
    stalemate_fen = "7k/5K2/8/6Q1/8/8/8/8 w - - 0 1"
    stalemate_engine = SinglePvTerminalEngine()
    stalemate_service = TrainingService(session_factory, stalemate_engine, offline_settings)
    stalemate_id = start_training_game(session_factory, initial_fen=stalemate_fen)
    with session_scope(session_factory) as session:
        stalemate_state = GameRepository(session).append_moves(
            stalemate_id, OWNER, expected_revision=1, moves=("g5g6",), status=GameStatus.FINISHED
        )

    await stalemate_service.observe_player_move(OWNER, stalemate_state, 0, "g5g6")

    with session_scope(session_factory) as session:
        stalemate_cp = AnalysisRepository(session).find(stalemate_id, OWNER, 0)
    assert stalemate_cp is not None
    assert stalemate_cp.score_after == Score(centipawns=0)
    assert stalemate_cp.centipawn_loss > 200
    assert len(stalemate_engine.analysed) == 1


async def test_late_training_observer_skips_checkpoint_after_undo_and_replacement_move(
    session_factory: sessionmaker[Session],
    offline_settings: Settings,
) -> None:
    import asyncio

    started = asyncio.Event()
    release = asyncio.Event()

    class DelayedEngine(FakeEngine):
        async def analyse(
            self,
            board: chess.Board,
            search_time: float | None = None,
            candidates: int | None = None,
        ) -> PositionAnalysis:
            started.set()
            await release.wait()
            return await super().analyse(board, search_time=search_time, candidates=candidates)

    engine = DelayedEngine(scores={"d2d4": 250, "e2e4": 0}, default=0)
    service = TrainingService(session_factory, engine, offline_settings)
    game_id = start_training_game(session_factory)
    with session_scope(session_factory) as session:
        played_e4 = GameRepository(session).append_moves(game_id, OWNER, expected_revision=1, moves=("e2e4",))

    observer = asyncio.create_task(service.observe_player_move(OWNER, played_e4, 0, "e2e4"))
    await asyncio.wait_for(started.wait(), timeout=2.0)

    # Player undoes e2e4 and plays d2d4 while the observer for e2e4 is still running.
    with session_scope(session_factory) as session:
        repo = GameRepository(session)
        undone = repo.truncate_moves(game_id, OWNER, expected_revision=played_e4.revision, keep_plies=0)
        repo.append_moves(game_id, OWNER, expected_revision=undone.revision, moves=("d2d4", "e7e5"))

    release.set()
    await observer

    with session_scope(session_factory) as session:
        assert AnalysisRepository(session).find(game_id, OWNER, 0) is None
