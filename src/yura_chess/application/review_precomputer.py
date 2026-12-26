"""Low-priority background continuation for incomplete post-game reviews.

Owned once per application instance in the FastAPI lifespan. Only triggered
when a player's own review request could not finish inside one Alice turn;
never scheduled speculatively on every game end and never for synthetic test
traffic. Every search runs through `analyse_review_background` (reserving at
least one idle Stockfish worker for live moves and yielding when any live
request is waiting), and every database read/write runs off the event loop with
short per-operation sessions.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from dataclasses import dataclass
from time import monotonic
from typing import Literal

import chess
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from yura_chess.application.review_service import REVIEW_CANDIDATES, board_before, player_position_hashes
from yura_chess.application.training_service import PositionSearch
from yura_chess.domain.analysis import (
    AnalysisCheckpoint,
    AnalysisEngineSettings,
    PositionAnalysis,
    centipawn_loss,
    position_hash,
    terminal_score_after_move,
)
from yura_chess.domain.game import GameState, GameStatus, PlayerColor
from yura_chess.engine.stockfish import EngineSearchTimeoutError, EngineUnavailableError
from yura_chess.settings import Settings
from yura_chess.storage.analysis_repository import AnalysisRepository
from yura_chess.storage.database import run_transaction_with_deadlock_retry, session_scope
from yura_chess.storage.game_repository import GameRepository

logger = logging.getLogger(__name__)

MAX_QUEUE_SIZE = 8
CHUNK_PLIES = 4
MAX_PLIES_PER_GAME = 60
JOB_TTL_SECONDS = 30.0
BUSY_BACKOFF_SECONDS = 0.5
MAX_BUSY_RETRIES = 6

_ChunkStatus = Literal["done", "more", "busy", "paused", "invalid"]
_PlyStatus = Literal["saved", "busy", "paused", "invalid"]


@dataclass(slots=True)
class _ReviewJob:
    owner_key: str
    game_id: str
    expected_revision: int
    enqueued_at: float
    plies_valued: int = 0
    busy_retries: int = 0
    ready_at: float = 0.0
    interrupted: bool = False
    reschedule_requested: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.owner_key, self.game_id)


class ReviewPrecomputer:
    """Single-worker bounded queue that finishes incomplete reviews in short slices."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        engine: PositionSearch,
        settings: Settings,
        *,
        max_queue_size: int = MAX_QUEUE_SIZE,
        chunk_plies: int = CHUNK_PLIES,
        max_plies_per_game: int = MAX_PLIES_PER_GAME,
        job_ttl_seconds: float = JOB_TTL_SECONDS,
        busy_backoff_seconds: float = BUSY_BACKOFF_SECONDS,
        max_busy_retries: int = MAX_BUSY_RETRIES,
    ) -> None:
        self._session_factory = session_factory
        self._engine = engine
        self._settings = settings
        self._max_queue_size = max_queue_size
        self._chunk_plies = chunk_plies
        self._max_plies_per_game = max_plies_per_game
        self._job_ttl_seconds = job_ttl_seconds
        self._busy_backoff_seconds = busy_backoff_seconds
        self._max_busy_retries = max_busy_retries

        self._queue: deque[_ReviewJob] = deque()
        self._pending_keys: set[tuple[str, str]] = set()
        self._active_jobs: dict[tuple[str, str], _ReviewJob] = {}
        self._foreground_counts: dict[tuple[str, str], int] = {}
        self._active_plies: dict[tuple[str, str], dict[int, asyncio.Event]] = {}
        self._wakeup = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._running = False
        self._stopping = False
        self._worker_task: asyncio.Task[None] | None = None

    def start(self) -> None:
        """Start the single background worker task."""
        if self._running:
            return
        self._running = True
        self._stopping = False
        self._stop_event.clear()
        self._wakeup.clear()
        self._worker_task = asyncio.create_task(self._worker_loop(), name="review-precomputer")

    async def stop(self) -> None:
        """Stop accepting jobs, wake sleepers, and wait for any single in-flight ply."""
        self._stopping = True
        self._running = False
        self._stop_event.set()
        self._wakeup.set()
        while self._queue:
            dropped = self._queue.popleft()
            if dropped.key not in self._active_jobs:
                self._pending_keys.discard(dropped.key)
        task, self._worker_task = self._worker_task, None
        if task is None:
            self._pending_keys.clear()
            self._queue.clear()
            return
        cancelled = False
        try:
            while not task.done():
                try:
                    # Shield the worker so cancelling a caller awaiting stop() never
                    # cancels an in-flight Stockfish search and never lets lifespan
                    # run pool.stop() / engine.dispose() while the worker still runs.
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    cancelled = True
        finally:
            if task.done():
                self._pending_keys.clear()
                self._queue.clear()
            else:
                self._worker_task = task
        if cancelled:
            raise asyncio.CancelledError

    def schedule(self, owner_key: str, game_id: str, expected_revision: int) -> bool:
        """Enqueue one finished game for low-priority continuation; never raises."""
        if not self._settings.review_background_enabled:
            return False
        if not self._running or self._stopping:
            return False
        if getattr(self._engine, "size", 2) <= 1:
            return False
        key = (owner_key, game_id)
        if self.is_foreground_active(key):
            return False
        if key in self._pending_keys:
            active = self._active_jobs.get(key)
            if active is not None:
                # Foreground finished incomplete while this job was wrapping up its
                # in-flight ply: remember to re-enqueue it once the ply commits.
                active.expected_revision = expected_revision
                active.reschedule_requested = True
                return True
            return False
        # Bound total tracked games (queued + currently running) to max_queue_size.
        if len(self._pending_keys) >= self._max_queue_size:
            return False
        self._pending_keys.add(key)
        self._queue.append(
            _ReviewJob(
                owner_key=owner_key,
                game_id=game_id,
                expected_revision=expected_revision,
                enqueued_at=monotonic(),
            )
        )
        self._wakeup.set()
        return True

    def begin_foreground(self, owner_key: str, game_id: str) -> None:
        """Pause background work on this game and mark any running chunk interrupted."""
        key = (owner_key, game_id)
        self._foreground_counts[key] = self._foreground_counts.get(key, 0) + 1
        active = self._active_jobs.get(key)
        if active is not None:
            active.interrupted = True

    def end_foreground(self, owner_key: str, game_id: str) -> None:
        """Release one synchronous review hold on this game."""
        key = (owner_key, game_id)
        remaining = self._foreground_counts.get(key, 0) - 1
        if remaining <= 0:
            self._foreground_counts.pop(key, None)
        else:
            self._foreground_counts[key] = remaining

    def is_foreground_active(self, key: tuple[str, str]) -> bool:
        return self._foreground_counts.get(key, 0) > 0

    def begin_ply(self, owner_key: str, game_id: str, ply: int) -> asyncio.Event | None:
        """Claim one ply for valuation, or return the event of an active peer valuing it."""
        key = (owner_key, game_id)
        per_game = self._active_plies.setdefault(key, {})
        existing = per_game.get(ply)
        if existing is not None:
            return existing
        per_game[ply] = asyncio.Event()
        return None

    def end_ply(self, owner_key: str, game_id: str, ply: int) -> None:
        """Release a claimed ply and wake any waiters."""
        key = (owner_key, game_id)
        per_game = self._active_plies.get(key)
        if per_game is None:
            return
        event = per_game.pop(ply, None)
        if not per_game:
            self._active_plies.pop(key, None)
        if event is not None:
            event.set()

    def _is_expired(self, job: _ReviewJob) -> bool:
        return monotonic() - job.enqueued_at >= self._job_ttl_seconds

    async def _wait_until(self, delay: float) -> None:
        if delay <= 0 or self._stopping:
            return
        self._wakeup.clear()
        if self._stopping:
            return
        try:
            await asyncio.wait_for(self._wakeup.wait(), timeout=delay)
        except TimeoutError:
            return

    def _pop_ready_job(self) -> tuple[_ReviewJob | None, float]:
        """Return the first ready job, or `(None, wait_seconds)` if all queued jobs are backed off."""
        now = monotonic()
        earliest_wait = float("inf")
        for _ in range(len(self._queue)):
            candidate = self._queue[0]
            if candidate.ready_at <= now:
                return self._queue.popleft(), 0.0
            earliest_wait = min(earliest_wait, candidate.ready_at - now)
            self._queue.rotate(-1)
        return None, earliest_wait

    async def _worker_loop(self) -> None:
        try:
            while not self._stopping:
                if not self._queue:
                    self._wakeup.clear()
                    if self._stopping:
                        break
                    await self._wakeup.wait()
                    continue
                job, wait_seconds = self._pop_ready_job()
                if job is None:
                    await self._wait_until(wait_seconds)
                    continue
                key = job.key
                if self._stopping or self.is_foreground_active(key) or self._is_expired(job):
                    self._pending_keys.discard(key)
                    continue
                outcome, valued = await self._run_chunk(job)
                job.plies_valued += valued
                if valued > 0:
                    job.busy_retries = 0
                if outcome == "more":
                    if (
                        self._stopping
                        or self.is_foreground_active(key)
                        or self._is_expired(job)
                        or job.plies_valued >= self._max_plies_per_game
                    ):
                        self._pending_keys.discard(key)
                    else:
                        job.ready_at = 0.0
                        job.reschedule_requested = False
                        self._queue.append(job)
                        await asyncio.sleep(0)
                elif outcome == "paused":
                    if (
                        job.reschedule_requested
                        and not self._stopping
                        and not self.is_foreground_active(key)
                        and not self._is_expired(job)
                        and job.plies_valued < self._max_plies_per_game
                    ):
                        job.reschedule_requested = False
                        job.interrupted = False
                        job.ready_at = 0.0
                        self._queue.append(job)
                        await asyncio.sleep(0)
                    else:
                        self._pending_keys.discard(key)
                elif outcome == "busy":
                    job.busy_retries += 1
                    if (
                        self._stopping
                        or self.is_foreground_active(key)
                        or self._is_expired(job)
                        or job.busy_retries >= self._max_busy_retries
                    ):
                        self._pending_keys.discard(key)
                    else:
                        # Defer only this job so other ready games in the queue can run immediately.
                        job.ready_at = monotonic() + self._busy_backoff_seconds
                        self._queue.append(job)
                else:
                    self._pending_keys.discard(key)
        finally:
            self._active_jobs.clear()
            self._pending_keys.clear()
            self._queue.clear()

    async def _run_chunk(self, job: _ReviewJob) -> tuple[_ChunkStatus, int]:
        job.interrupted = False
        self._active_jobs[job.key] = job
        try:
            try:
                loaded = await run_in_threadpool(self._load_missing, job)
            except Exception:  # noqa: BLE001 - background work must never crash the worker
                logger.warning("background review load failed", exc_info=True)
                return "invalid", 0
            if loaded is None:
                return "invalid", 0
            game, missing = loaded
            if not missing:
                return "done", 0
            remaining_cap = self._max_plies_per_game - job.plies_valued
            if remaining_cap <= 0:
                return "done", 0
            batch = missing[: min(self._chunk_plies, remaining_cap)]
            valued = 0
            for ply in batch:
                if self._stopping or job.interrupted or self.is_foreground_active(job.key) or self._is_expired(job):
                    return "paused", valued
                if self.begin_ply(job.owner_key, job.game_id, ply) is not None:
                    return "paused", valued
                try:
                    status = await self._value_one_ply(job, game, ply)
                except Exception:  # noqa: BLE001 - keep the worker healthy across unexpected errors
                    logger.warning("background review valuation failed", exc_info=True)
                    return "invalid", valued
                finally:
                    self.end_ply(job.owner_key, job.game_id, ply)
                if status == "busy":
                    return "busy", valued
                if status == "paused":
                    return "paused", valued
                if status == "invalid":
                    return "invalid", valued
                valued += 1
                if job.interrupted or self.is_foreground_active(job.key):
                    return "paused", valued
            if len(missing) > len(batch) and job.plies_valued + valued < self._max_plies_per_game:
                return "more", valued
            return "done", valued
        finally:
            self._active_jobs.pop(job.key, None)

    def _load_missing(self, job: _ReviewJob) -> tuple[GameState, list[int]] | None:
        with session_scope(self._session_factory) as session:
            try:
                game = GameRepository(session).load(job.game_id, job.owner_key)
            except LookupError:
                return None
            if game.status is GameStatus.ACTIVE or game.revision != job.expected_revision:
                return None
            stored = AnalysisRepository(session).list_for_game(game.id, job.owner_key)
        expected_hashes = player_position_hashes(game)
        known = {
            point.ply
            for point in stored
            if point.ply in expected_hashes and point.position_hash == expected_hashes[point.ply]
        }
        missing = [ply for ply in expected_hashes if ply not in known]
        return game, missing

    async def _value_one_ply(self, job: _ReviewJob, game: GameState, ply: int) -> _PlyStatus:
        board = board_before(game, ply)
        mover = PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK
        before = await self._analyse_background(board)
        if before is None:
            return "busy"
        score_before = before.score_for(mover)
        move_uci = game.moves[ply]
        after = terminal_score_after_move(board, move_uci, mover)
        if after is None:
            matched = next((c for c in before.candidates if c.move == move_uci), None)
            if matched is not None:
                after = matched.score if mover is before.side_to_move else matched.score.inverted()
            else:
                if self._stopping:
                    return "paused"
                after_board = board.copy(stack=False)
                after_board.push(chess.Move.from_uci(move_uci))
                after_analysis = await self._analyse_background(after_board)
                if after_analysis is None:
                    return "busy"
                after = after_analysis.score_for(mover)
        if score_before is None or after is None:
            return "busy"
        checkpoint = AnalysisCheckpoint(
            game_id=game.id,
            owner_key=job.owner_key,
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
        persisted = await run_in_threadpool(self._persist_checkpoint, job, ply, move_uci, checkpoint)
        return "saved" if persisted else "invalid"

    def _persist_checkpoint(
        self,
        job: _ReviewJob,
        ply: int,
        expected_move_uci: str,
        checkpoint: AnalysisCheckpoint,
    ) -> bool:
        def write(session: Session) -> bool:
            try:
                current = GameRepository(session).load(job.game_id, job.owner_key, for_update=True)
            except LookupError:
                return False
            if current.status is GameStatus.ACTIVE or current.revision != job.expected_revision:
                return False
            if ply >= len(current.moves) or current.moves[ply] != expected_move_uci:
                return False
            AnalysisRepository(session).upsert(checkpoint, preserve_existing=True)
            return True

        return run_transaction_with_deadlock_retry(self._session_factory, write)

    async def _analyse_background(self, board: chess.Board) -> PositionAnalysis | None:
        search_time = self._settings.engine_review_time_seconds
        deadline = min(
            self._settings.engine_review_deadline_seconds,
            self._settings.engine_analysis_deadline_seconds,
        )
        try:
            analyse_bg = getattr(self._engine, "analyse_review_background", None)
            if analyse_bg is not None:
                result: PositionAnalysis = await analyse_bg(
                    board,
                    search_time=search_time,
                    candidates=REVIEW_CANDIDATES,
                    deadline=deadline,
                )
                return result
            return await self._engine.analyse(board, search_time=search_time, candidates=REVIEW_CANDIDATES)
        except (EngineUnavailableError, EngineSearchTimeoutError):
            return None
