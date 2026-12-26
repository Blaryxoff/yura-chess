"""Go through a finished game without changing a single thing in it.

The reviewed game is over: its UCI history, revision and status are read here and
never written. The only rows this service owns are the analysis checkpoints it
fills in and the review cursor that remembers where the reading stopped.

Valuing a whole game is far too much work for one voice turn, so each request
values at most `PLIES_PER_REQUEST` player moves, always with no transaction open,
and says honestly how far it got. The checkpoints themselves are the memo: a
later request simply skips the plies that already have one, which is what makes
an interrupted review resumable and a re-delivered request harmless.

A checkpoint is written by value, so re-analysing a move stores the same verdict
it stored the first time.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

import chess
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.application.command_router import ReviewQuestion, ReviewRequest
from yura_chess.application.game_service import select_game_engine
from yura_chess.application.training_service import PositionSearch
from yura_chess.domain.analysis import (
    BLUNDER_CENTIPAWNS,
    MISTAKE_CENTIPAWNS,
    AnalysisCheckpoint,
    AnalysisEngineSettings,
    MoveCandidate,
    MoveQuality,
    PositionAnalysis,
    Score,
    centipawn_loss,
    position_hash,
    terminal_score_after_move,
)
from yura_chess.domain.game import GameMode, GameState, PlayerColor
from yura_chess.domain.results import GameEnd, final_outcome
from yura_chess.domain.review import GameReview, ReviewSection
from yura_chess.engine.stockfish import EngineSearchTimeoutError, EngineUnavailableError
from yura_chess.presentation import pgn
from yura_chess.presentation.move_speech import Speech, describe_move
from yura_chess.settings import Settings
from yura_chess.storage.analysis_repository import AnalysisRepository
from yura_chess.storage.database import run_transaction_with_deadlock_retry, session_scope
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.review_repository import ReviewRepository, ReviewRevisionConflictError

# How many player moves one voice turn may value; the rest waits for «продолжить
# разбор». The Alice budget and fast review profile set this upper bound.
PLIES_PER_REQUEST = 16
REVIEW_CANDIDATES = 1

_CONTINUE = " Скажите «продолжить разбор»."
_PGN_PREVIEW_LIMIT = 850
_FOREGROUND_WAIT_LIMIT_SECONDS = 0.4
_ANALYSIS_IDLE_PLY = 0
_ANALYSIS_PENDING_PLY = 1
_MISTAKES_PAGE_COUNT = 0
_MISTAKES_PAGE_MAIN = 1
_RESUMABLE_ANALYSIS_QUESTIONS = frozenset(
    {
        ReviewQuestion.SUMMARY,
        ReviewQuestion.MISTAKE_COUNT,
        ReviewQuestion.TURNING_POINT,
        ReviewQuestion.MAIN_MISTAKE,
    }
)


@dataclass(frozen=True, slots=True)
class ReviewAnswer:
    """One spoken review answer together with whether every player move is valued."""

    speech: Speech
    complete: bool
    question: ReviewQuestion


class ReviewPrecomputeCoordinator(Protocol):
    """Background continuation hook owned once per application instance."""

    def schedule(self, owner_key: str, game_id: str, expected_revision: int) -> bool: ...

    def begin_foreground(self, owner_key: str, game_id: str) -> None: ...

    def end_foreground(self, owner_key: str, game_id: str) -> None: ...

    def begin_ply(self, owner_key: str, game_id: str, ply: int) -> asyncio.Event | None: ...

    def end_ply(self, owner_key: str, game_id: str, ply: int) -> None: ...


class ReviewService:
    """Answer questions about a finished game; the game itself stays untouched."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        engine: PositionSearch,
        settings: Settings,
        precomputer: ReviewPrecomputeCoordinator | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._engine = engine
        self._settings = settings
        self._precomputer = precomputer

    async def answer(
        self,
        owner_key: str,
        game: GameState,
        request: ReviewRequest,
        *,
        deadline: float | None = None,
        pending_question: ReviewQuestion | None = None,
        allow_background: bool = True,
    ) -> Speech:
        """Answer one review question, valuing at most one bounded batch of moves."""
        result = await self.answer_with_status(
            owner_key,
            game,
            request,
            deadline=deadline,
            pending_question=pending_question,
            allow_background=allow_background,
        )
        return result.speech

    async def answer_with_status(
        self,
        owner_key: str,
        game: GameState,
        request: ReviewRequest,
        *,
        deadline: float | None = None,
        pending_question: ReviewQuestion | None = None,
        allow_background: bool = True,
    ) -> ReviewAnswer:
        """Answer one review question and report whether the valuation is complete."""
        if request.question is ReviewQuestion.EXIT:
            return ReviewAnswer(self.close(owner_key, game), complete=True, question=request.question)
        if request.question is ReviewQuestion.PGN:
            return ReviewAnswer(self._pgn(owner_key, game), complete=True, question=request.question)
        if request.question is ReviewQuestion.MOVES:
            return ReviewAnswer(self.dictate(owner_key, game, step=0), complete=True, question=request.question)

        stored_review = self._find_review(owner_key, game) if request.question is ReviewQuestion.CONTINUE else None
        if (
            request.question is ReviewQuestion.CONTINUE
            and pending_question not in _RESUMABLE_ANALYSIS_QUESTIONS
            and stored_review is not None
            and stored_review.section is ReviewSection.MOVES
            and stored_review.ply == _ANALYSIS_IDLE_PLY
        ):
            # Pure dictation resume with no incomplete analysis pending: avoid wasting engine searches.
            return ReviewAnswer(
                self._dictate_page(owner_key, game, stored_review, stored_review.page),
                complete=True,
                question=ReviewQuestion.MOVES,
            )

        hard_deadline = deadline if deadline is not None else monotonic() + self._settings.webhook_deadline_seconds
        latest_search_start = self._latest_search_start(hard_deadline)
        losses, complete, best_moves = await self._valuations(owner_key, game, latest_search_start)
        if not complete and allow_background and self._precomputer is not None:
            self._precomputer.schedule(owner_key, game.id, game.revision)

        effective_question: ReviewQuestion = request.question
        if request.question is ReviewQuestion.CONTINUE:
            review = self._find_review(owner_key, game)
            if complete and review is not None and review.ply != _ANALYSIS_IDLE_PLY:
                self._set_cursor(owner_key, game, review, review.section, review.page, ply=_ANALYSIS_IDLE_PLY)
                review = self._find_review(owner_key, game)
            if pending_question in _RESUMABLE_ANALYSIS_QUESTIONS:
                effective_question = pending_question
            elif complete and review is not None and review.section is ReviewSection.MOVES:
                return ReviewAnswer(
                    self._dictate_page(owner_key, game, review, review.page),
                    complete=True,
                    question=ReviewQuestion.MOVES,
                )
            elif review is not None and review.section is not ReviewSection.MOVES:
                effective_question = _question_for_cursor(review.section, review.page)
            else:
                effective_question = ReviewQuestion.SUMMARY
        elif not complete:
            self._record_analysis_cursor(owner_key, game, request.question, pending=True)
        else:
            self._update_existing_analysis_cursor(owner_key, game, request.question)

        if effective_question is ReviewQuestion.MISTAKE_COUNT:
            speech = Speech.of(_counts_text(losses, complete) + _partial_tail(game, losses, complete))
        elif effective_question is ReviewQuestion.TURNING_POINT:
            speech = await self._turning_point_speech(game, losses, complete, best_moves, latest_search_start)
        elif effective_question is ReviewQuestion.MAIN_MISTAKE:
            speech = await self._main_mistake_speech(game, losses, complete, best_moves, latest_search_start)
        else:
            speech = await self._summary(game, losses, complete, best_moves, latest_search_start)
        return ReviewAnswer(speech, complete=complete, question=effective_question)

    def dictate(self, owner_key: str, game: GameState, step: int) -> Speech:
        """Read the moves page by page; `step` moves the stored cursor."""
        review = self._open(owner_key, game)
        return self._dictate_page(owner_key, game, review, 0 if step == 0 else review.page + step)

    def _dictate_page(self, owner_key: str, game: GameState, review: GameReview, page: int) -> Speech:
        pages = pgn.move_pages(game)
        page = max(0, min(page, len(pages) - 1))
        self._set_cursor(owner_key, game, review, ReviewSection.MOVES, page, ply=review.ply)
        lines = pages[page]
        if not lines:
            return Speech.of("В этой партии ходов не было.")
        tail = " Скажите «дальше»." if page + 1 < len(pages) else " Конец партии. Скажите «выйти из разбора»."
        return Speech.of(" ".join(lines) + tail)

    def close(self, owner_key: str, game: GameState) -> Speech:
        """Forget the cursor; the game and its checkpoints stay as they are."""
        with session_scope(self._session_factory) as session:
            ReviewRepository(session).finish(game.id, owner_key)
        return Speech.of("Закрываю разбор. Скажите «новая игра» или «реванш».")

    @staticmethod
    def branch_prompt() -> Speech:
        """Ask before starting a training branch; nothing is created yet."""
        return Speech.of("Сыграть переломную позицию заново в режиме тренера? Скажите «да» или «нет».")

    async def start_branch(
        self,
        owner_key: str,
        game: GameState,
        *,
        deadline: float | None = None,
        allow_background: bool = True,
    ) -> tuple[str | None, Speech]:
        """Open a training game from the turning-point position.

        The branch is a new game with its own id: the finished one keeps its
        history, revision and status exactly as they were.
        """
        hard_deadline = deadline if deadline is not None else monotonic() + self._settings.webhook_deadline_seconds
        losses, complete, _ = await self._valuations(owner_key, game, self._latest_search_start(hard_deadline))
        if not complete:
            if allow_background and self._precomputer is not None:
                self._precomputer.schedule(owner_key, game.id, game.revision)
            return None, Speech.of("Разбор еще не закончен. Скажите «продолжить разбор», затем повторите запрос.")
        turning = _turning_point(losses)
        if turning is None:
            return None, Speech.of("Переломного момента я не нашел, переигрывать нечего.")
        board = _board_before(game, turning.ply)

        def create_branch(session: Session) -> GameState:
            engine = select_game_engine(session, owner_key, game.engine)
            return GameRepository(session).create_game(
                owner_key,
                game.player_color,
                engine,
                initial_fen=board.fen(),
                mode=GameMode.TRAINING,
            )

        branch = run_transaction_with_deadlock_retry(self._session_factory, create_branch)
        number = board.fullmove_number
        side = "чёрными" if game.player_color is PlayerColor.BLACK else "белыми"
        return branch.id, Speech.of(
            f"Играем с хода {number} в режиме тренера. Прошлая партия сохранена. "
            f"Вы играете {side}. Скажите «какая позиция» или назовите ход."
        )

    async def _summary(
        self,
        game: GameState,
        losses: dict[int, AnalysisCheckpoint],
        complete: bool,
        best_moves: dict[int, str],
        better_deadline: float,
    ) -> Speech:
        parts = [_result_text(game), _counts_text(losses, complete)]
        if not complete:
            worst = _worst(losses, MISTAKE_CENTIPAWNS)
            if worst is not None:
                parts.append(f"Пока самая серьёзная ошибка — {_move_reference(game, worst.ply)}.")
            return Speech.of(" ".join(parts) + _partial_tail(game, losses, complete))
        turning = _turning_point(losses)
        if turning is not None:
            parts.append(f"Перелом — {_move_reference(game, turning.ply)}.")
            better = await self._better_move(game, turning.ply, best_moves, better_deadline)
            if better is not None:
                parts.append(f"Практичнее было {better}.")
        parts.append("Скажите «где перелом», «главная ошибка» или «продиктуй ходы».")
        return Speech.of(" ".join(parts))

    async def _turning_point_speech(
        self,
        game: GameState,
        losses: dict[int, AnalysisCheckpoint],
        complete: bool,
        best_moves: dict[int, str],
        better_deadline: float,
    ) -> Speech:
        turning = _turning_point(losses)
        if turning is None:
            if not complete:
                lead = "Пока не удалось оценить ни одного хода." if not losses else "Пока не вижу перелома."
                return Speech.of(lead + _partial_tail(game, losses, complete))
            return Speech.of("Резкого перелома в этой партии не было.")
        better = await self._better_move(game, turning.ply, best_moves, better_deadline)
        alternative = f" Практичнее было {better}." if better is not None else ""
        label = "Перелом" if complete else "Возможный перелом"
        branch = " Можно сказать «сыграть эту позицию заново»." if complete else ""
        return Speech.of(
            f"{label} — {_move_reference(game, turning.ply)}. {_review_loss_sentence(turning)}"
            f"{alternative}{branch}" + _partial_tail(game, losses, complete)
        )

    async def _main_mistake_speech(
        self,
        game: GameState,
        losses: dict[int, AnalysisCheckpoint],
        complete: bool,
        best_moves: dict[int, str],
        better_deadline: float,
    ) -> Speech:
        worst = _worst(losses, MISTAKE_CENTIPAWNS)
        if worst is None:
            if not complete:
                lead = "Пока не удалось оценить ни одного хода." if not losses else "Пока не вижу существенных ошибок."
                return Speech.of(lead + _partial_tail(game, losses, complete))
            return Speech.of("Существенных ошибок я не нашёл.")
        better = await self._better_move(game, worst.ply, best_moves, better_deadline)
        alternative = f" Практичнее было {better}." if better is not None else ""
        label = "Главная ошибка" if complete else "Пока самая серьёзная ошибка"
        return Speech.of(
            f"{label} — {_move_reference(game, worst.ply)}. {_review_loss_sentence(worst)}"
            f"{alternative}" + _partial_tail(game, losses, complete)
        )

    def _pgn(self, owner_key: str, game: GameState) -> Speech:
        """The export for the screen; the same moves stay available by voice."""
        review = self._open(owner_key, game)
        self._set_cursor(owner_key, game, review, ReviewSection.MOVES, 0)
        export = pgn.export(game, final_outcome(game))
        if len(export) > _PGN_PREVIEW_LIMIT:
            prefix = export[:_PGN_PREVIEW_LIMIT].rsplit(" ", 1)[0]
            return Speech(
                text=f"Запись PGN сокращена.\n{prefix}\n\nЧтобы услышать все ходы, скажите «продиктуй партию».",
                tts="Запись PGN сокращена. Чтобы услышать все ходы, скажите «продиктуй партию».",
            )
        return Speech(
            text=export,
            tts="Запись партии в PGN. Чтобы услышать ходы, скажите «продиктуй партию».",
        )

    def _find_review(self, owner_key: str, game: GameState) -> GameReview | None:
        with session_scope(self._session_factory) as session:
            return ReviewRepository(session).find(game.id, owner_key)

    def _record_analysis_cursor(
        self,
        owner_key: str,
        game: GameState,
        question: ReviewQuestion,
        *,
        pending: bool,
    ) -> None:
        """Remember which analysis question is waiting for «продолжить разбор»."""
        cursor = _cursor_for_question(question)
        if cursor is None:
            return
        section, page = cursor
        review = self._open(owner_key, game)
        ply = _ANALYSIS_PENDING_PLY if pending else _ANALYSIS_IDLE_PLY
        self._set_cursor(owner_key, game, review, section, page, ply=ply)

    def _update_existing_analysis_cursor(
        self,
        owner_key: str,
        game: GameState,
        question: ReviewQuestion,
    ) -> None:
        """Update any existing cursor once a player asks a new analysis question."""
        cursor = _cursor_for_question(question)
        if cursor is None:
            return
        review = self._find_review(owner_key, game)
        if review is not None:
            section, page = cursor
            self._set_cursor(owner_key, game, review, section, page, ply=_ANALYSIS_IDLE_PLY)

    def _review_deadline(self) -> float:
        return min(
            self._settings.engine_review_deadline_seconds,
            self._settings.engine_analysis_deadline_seconds,
        )

    def _latest_search_start(self, hard_deadline: float) -> float:
        # `StockfishPool.analyse_review` bounds acquire + search together under
        # the effective review deadline (+0.25 s grace); reserve reply time on
        # top so a search never runs into webhook cancellation.
        worst_case_search = self._review_deadline() + 0.25
        return hard_deadline - worst_case_search - 0.45

    async def _valuations(
        self,
        owner_key: str,
        game: GameState,
        latest_search_start: float | None = None,
    ) -> tuple[dict[int, AnalysisCheckpoint], bool, dict[int, str]]:
        """Value the player's moves, at most one batch per request.

        Returns what is known so far, whether every player move is valued, and
        the best-move UCIs observed during this request so callers can reuse
        them without a redundant engine search.
        """
        if self._precomputer is not None:
            self._precomputer.begin_foreground(owner_key, game.id)
        try:
            expected_hashes = player_position_hashes(game)
            with session_scope(self._session_factory) as session:
                stored = AnalysisRepository(session).list_for_game(game.id, owner_key)
            known = {
                point.ply: point
                for point in stored
                if point.ply in expected_hashes and point.position_hash == expected_hashes[point.ply]
            }
            best_moves: dict[int, str] = {}
            missing = [ply for ply in expected_hashes if ply not in known]
            waited_for_peer = False
            for ply in missing[:PLIES_PER_REQUEST]:
                if latest_search_start is not None and monotonic() >= latest_search_start:
                    return known, False, best_moves
                if self._precomputer is not None:
                    if waited_for_peer:
                        with session_scope(self._session_factory) as session:
                            cached = AnalysisRepository(session).find(game.id, owner_key, ply)
                        if cached is not None and cached.position_hash == expected_hashes[ply]:
                            known[ply] = cached
                            continue
                    existing = self._precomputer.begin_ply(owner_key, game.id, ply)
                    if existing is not None:
                        waited_for_peer = True
                        wait_limit = _FOREGROUND_WAIT_LIMIT_SECONDS
                        if latest_search_start is not None:
                            wait_limit = min(wait_limit, latest_search_start - monotonic())
                        if wait_limit <= 0:
                            return known, False, best_moves
                        try:
                            await asyncio.wait_for(existing.wait(), timeout=wait_limit)
                        except TimeoutError:
                            return known, False, best_moves
                        with session_scope(self._session_factory) as session:
                            reloaded = AnalysisRepository(session).find(game.id, owner_key, ply)
                        if reloaded is not None and reloaded.position_hash == expected_hashes[ply]:
                            known[ply] = reloaded
                            continue
                        # Peer finished without storing this ply; claim it once if still within budget.
                        if latest_search_start is not None and monotonic() >= latest_search_start:
                            return known, False, best_moves
                        if self._precomputer.begin_ply(owner_key, game.id, ply) is not None:
                            return known, False, best_moves
                    try:
                        result = await self._value_ply(owner_key, game, ply, latest_search_start)
                    finally:
                        self._precomputer.end_ply(owner_key, game.id, ply)
                else:
                    result = await self._value_ply(owner_key, game, ply, latest_search_start)
                if result is None:
                    # A busy or slow engine leaves the rest for the next request.
                    return known, False, best_moves
                checkpoint, best_move = result
                known[checkpoint.ply] = checkpoint
                if best_move is not None:
                    best_moves[checkpoint.ply] = best_move
            return known, len(missing) <= PLIES_PER_REQUEST, best_moves
        finally:
            if self._precomputer is not None:
                self._precomputer.end_foreground(owner_key, game.id)

    async def _value_ply(
        self,
        owner_key: str,
        game: GameState,
        ply: int,
        latest_search_start: float | None = None,
    ) -> tuple[AnalysisCheckpoint, str | None] | None:
        """Value one played move under the fast review profile."""
        board = _board_before(game, ply)
        mover = PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK
        before = await self._analyse(board)
        if before is None:
            return None
        score_before = before.score_for(mover)
        after = await self._score_after(board, game.moves[ply], before, mover, latest_search_start)
        if score_before is None or after is None:
            return None
        checkpoint = AnalysisCheckpoint(
            game_id=game.id,
            owner_key=owner_key,
            ply=ply,
            position_hash=position_hash(board.fen()),
            score_before=score_before,
            score_after=after,
            centipawn_loss=centipawn_loss(score_before, after),
            engine=AnalysisEngineSettings(
                depth=before.depth,
                search_time_ms=round(self._settings.engine_review_time_seconds * 1000),
                skill_level=self._settings.engine_analysis_skill_level,
            ),
        )
        best_move = before.best.move if before.best is not None else None
        with session_scope(self._session_factory) as session:
            saved = AnalysisRepository(session).upsert(checkpoint, preserve_existing=True)
            return saved, best_move

    async def _score_after(
        self,
        board: chess.Board,
        move_uci: str,
        before: PositionAnalysis,
        mover: PlayerColor,
        latest_search_start: float | None = None,
    ) -> Score | None:
        """Reuse the candidate for the played move; search again only if it is missing."""
        terminal = terminal_score_after_move(board, move_uci, mover)
        if terminal is not None:
            return terminal
        played = _candidate_for(before, move_uci)
        if played is not None:
            return played.score if mover is before.side_to_move else played.score.inverted()
        if latest_search_start is not None and monotonic() >= latest_search_start:
            return None
        after = board.copy(stack=False)
        after.push(chess.Move.from_uci(move_uci))
        analysis = await self._analyse(after)
        return analysis.score_for(mover) if analysis is not None else None

    async def _better_move(
        self,
        game: GameState,
        ply: int,
        best_moves: dict[int, str],
        deadline: float | None = None,
    ) -> str | None:
        """The move the engine would have played instead, named as a phrase."""
        board = _board_before(game, ply)
        cached = best_moves.get(ply)
        if cached is not None:
            if cached == game.moves[ply]:
                return None
            return describe_move(board, chess.Move.from_uci(cached)).text.rstrip(".")
        if deadline is not None and monotonic() >= deadline:
            return None
        analysis = await self._analyse(board)
        if analysis is None or analysis.best is None:
            return None
        if analysis.best.move == game.moves[ply]:
            return None
        return describe_move(board, chess.Move.from_uci(analysis.best.move)).text.rstrip(".")

    async def _analyse(self, board: chess.Board) -> PositionAnalysis | None:
        """`None` means the engine could not answer in time, never a bad position."""
        search_time = self._settings.engine_review_time_seconds
        deadline = self._review_deadline()
        try:
            analyse_review = getattr(self._engine, "analyse_review", None)
            if analyse_review is not None:
                result: PositionAnalysis = await analyse_review(
                    board,
                    search_time=search_time,
                    candidates=REVIEW_CANDIDATES,
                    deadline=deadline,
                )
                return result
            return await self._engine.analyse(board, search_time=search_time, candidates=REVIEW_CANDIDATES)
        except (EngineUnavailableError, EngineSearchTimeoutError):
            return None

    def _open(self, owner_key: str, game: GameState) -> GameReview:
        with session_scope(self._session_factory) as session:
            return ReviewRepository(session).start(game.id, owner_key)

    def _set_cursor(
        self,
        owner_key: str,
        game: GameState,
        review: GameReview,
        section: ReviewSection,
        page: int,
        *,
        ply: int = _ANALYSIS_IDLE_PLY,
    ) -> None:
        """Store the cursor absolutely, so re-reading the same page is a no-op."""
        if review.section is section and review.page == page and review.ply == ply:
            return
        for _ in range(2):
            try:
                with session_scope(self._session_factory) as session:
                    repository = ReviewRepository(session)
                    current = repository.find(game.id, owner_key)
                    if current is None:
                        current = repository.start(game.id, owner_key)
                    if current.section is section and current.page == page and current.ply == ply:
                        return
                    repository.set_cursor(game.id, owner_key, current.revision, section, ply=ply, page=page)
                return
            except ReviewRevisionConflictError:
                continue


def _cursor_for_question(question: ReviewQuestion) -> tuple[ReviewSection, int] | None:
    return {
        ReviewQuestion.MISTAKE_COUNT: (ReviewSection.MISTAKES, _MISTAKES_PAGE_COUNT),
        ReviewQuestion.MAIN_MISTAKE: (ReviewSection.MISTAKES, _MISTAKES_PAGE_MAIN),
        ReviewQuestion.TURNING_POINT: (ReviewSection.TURNING_POINT, 0),
        ReviewQuestion.SUMMARY: (ReviewSection.SUMMARY, 0),
    }.get(question)


def _question_for_cursor(section: ReviewSection, page: int) -> ReviewQuestion:
    if section is ReviewSection.MISTAKES:
        return ReviewQuestion.MAIN_MISTAKE if page == _MISTAKES_PAGE_MAIN else ReviewQuestion.MISTAKE_COUNT
    if section is ReviewSection.TURNING_POINT:
        return ReviewQuestion.TURNING_POINT
    return ReviewQuestion.SUMMARY


def player_plies(game: GameState) -> tuple[int, ...]:
    player_moves_first = game.player_color.to_chess() == chess.Board(game.initial_fen).turn
    return tuple(ply for ply in range(len(game.moves)) if (ply % 2 == 0) is player_moves_first)


def player_position_hashes(game: GameState) -> dict[int, str]:
    """Map each player ply to the position hash before that move in one forward pass."""
    board = chess.Board(game.initial_fen)
    player_turn = game.player_color.to_chess()
    hashes: dict[int, str] = {}
    for ply, uci in enumerate(game.moves):
        if board.turn == player_turn:
            hashes[ply] = position_hash(board.fen())
        board.push(chess.Move.from_uci(uci))
    return hashes


def board_before(game: GameState, ply: int) -> chess.Board:
    board = chess.Board(game.initial_fen)
    for uci in game.moves[:ply]:
        board.push(chess.Move.from_uci(uci))
    return board


_player_plies = player_plies
_board_before = board_before


def _candidate_for(analysis: PositionAnalysis, move_uci: str) -> MoveCandidate | None:
    for candidate in analysis.candidates:
        if candidate.move == move_uci:
            return candidate
    return None


def _turning_point(losses: dict[int, AnalysisCheckpoint]) -> AnalysisCheckpoint | None:
    """The move that decided the game, not merely the most expensive one.

    A turning point is the earliest move that gave a still playable position
    away for good; when no single move did that, it is the largest loss the
    thresholds still call a mistake.
    """
    for ply in sorted(losses):
        checkpoint = losses[ply]
        if checkpoint.centipawn_loss < MISTAKE_CENTIPAWNS:
            continue
        if checkpoint.score_before.as_centipawns() > -BLUNDER_CENTIPAWNS >= checkpoint.score_after.as_centipawns():
            return checkpoint
    return _worst(losses, MISTAKE_CENTIPAWNS)


def _worst(losses: dict[int, AnalysisCheckpoint], threshold: int) -> AnalysisCheckpoint | None:
    significant = [point for point in losses.values() if point.centipawn_loss >= threshold]
    if not significant:
        return None
    # The earliest of equally expensive moves: it is the one that started it.
    return max(significant, key=lambda point: (point.centipawn_loss, -point.ply))


def _counts_text(losses: dict[int, AnalysisCheckpoint], complete: bool = True) -> str:
    counted = [point.quality for point in losses.values()]
    blunders = counted.count(MoveQuality.BLUNDER)
    mistakes = counted.count(MoveQuality.MISTAKE)
    inaccuracies = counted.count(MoveQuality.INACCURACY)
    if not (blunders or mistakes or inaccuracies):
        if not complete:
            if not losses:
                return "Пока не удалось оценить ни одного хода."
            return "В проверенных ходах пока не вижу ошибок."
        return "Существенных ошибок я не нашёл."
    return f"Неточностей {inaccuracies}, ошибок {mistakes}, грубых ошибок {blunders}."


def _move_reference(game: GameState, ply: int) -> str:
    board = _board_before(game, ply)
    described = describe_move(board, chess.Move.from_uci(game.moves[ply])).text.rstrip(".")
    return f"ход {board.fullmove_number}, {described}"


def _partial_tail(game: GameState, losses: dict[int, AnalysisCheckpoint], complete: bool) -> str:
    if complete:
        return ""
    if not losses:
        return _CONTINUE
    return f" Пока разобрал {len(losses)} из {len(_player_plies(game))}.{_CONTINUE}"


def _review_loss_sentence(checkpoint: AnalysisCheckpoint) -> str:
    before, after = checkpoint.score_before, checkpoint.score_after
    if after.mate_in is not None and after.mate_in < 0 and (before.mate_in is None or before.mate_in > 0):
        return "После этого хода у соперника появился форсированный мат."
    if before.mate_in is not None and before.mate_in > 0 and (after.mate_in is None or after.mate_in < 0):
        return "Вы упустили форсированный мат."
    return f"Оценка снизилась на {_pawns(checkpoint.centipawn_loss)}."


def _pawns(centipawns: int) -> str:
    return f"{centipawns / 100:.1f} пешки"


def _result_text(game: GameState) -> str:
    outcome = final_outcome(game)
    if outcome is None:
        return "Партия не доиграна до конца."
    if outcome.end is GameEnd.RESIGNATION:
        return "Вы сдались."
    if outcome.winner is None:
        return "Партия закончилась вничью."
    return "Вы выиграли." if outcome.winner is game.player_color else "Вы проиграли."
