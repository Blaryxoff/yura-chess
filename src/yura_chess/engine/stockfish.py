"""Bounded pool of independent Stockfish UCI processes.

Each worker owns one process and one lock, so a search never crosses workers.
Blocking UCI calls run outside the event loop; a damaged worker is restarted on
its own and stays out of the idle set until it is ready again.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Iterable
from functools import partial
from time import monotonic
from typing import Protocol, TypeVar

import chess
import chess.engine
from starlette.concurrency import run_in_threadpool

from yura_chess.domain.analysis import PositionAnalysis, analysis_from_info
from yura_chess.domain.game import MAX_SKILL_LEVEL
from yura_chess.domain.strength import choose_move, move_loss_budget
from yura_chess.settings import Settings

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# The engine's own search limit is the real deadline; this only bounds the wait
# for a thread that ignored it, and such a thread makes its worker unusable.
_DEADLINE_GRACE_SECONDS = 0.25
_CANDIDATE_DEPTH = 8
_CANDIDATE_TIME_SECONDS = 0.18
_CANDIDATE_COUNT = 8


class EngineUnavailableError(RuntimeError):
    """No ready worker could be handed out within the acquisition timeout."""


class EngineSearchTimeoutError(RuntimeError):
    """A worker did not produce a move within the search deadline."""


class EngineProcess(Protocol):
    """One UCI process. Every method blocks and runs off the event loop."""

    def best_move(self, board: chess.Board, search_time: float, *, level: int | None = None) -> str: ...

    def analyse(self, board: chess.Board, search_time: float, multipv: int) -> PositionAnalysis: ...

    def close(self) -> None: ...


ProcessFactory = Callable[[], EngineProcess]


class StockfishProcess:
    """`python-chess` UCI process configured once at spawn time."""

    def __init__(self, path: str, threads: int, hash_mb: int, skill_level: int) -> None:
        self._engine = chess.engine.SimpleEngine.popen_uci(path)
        self._engine.configure({"Threads": threads, "Hash": hash_mb, "Skill Level": skill_level})
        self._default_skill_level = skill_level
        self._skill_level = skill_level

    def set_skill_level(self, skill_level: int) -> None:
        if skill_level == self._skill_level:
            return
        self._engine.configure({"Skill Level": skill_level})
        self._skill_level = skill_level

    def best_move(self, board: chess.Board, search_time: float, *, level: int | None = None) -> str:
        loss_budget = move_loss_budget(board, level) if level is not None else None
        self.set_skill_level(MAX_SKILL_LEVEL if level is not None else self._default_skill_level)
        if loss_budget is None:
            move = self._engine.play(board, chess.engine.Limit(time=search_time)).move
            uci = move.uci() if move is not None else None
        else:
            limit = chess.engine.Limit(time=min(search_time, _CANDIDATE_TIME_SECONDS), depth=_CANDIDATE_DEPTH)
            multipv = max(1, min(_CANDIDATE_COUNT, board.legal_moves.count()))
            with self._engine.analysis(board, limit, multipv=multipv) as search:
                lines = _last_completed_lines(search, multipv)
                best_move = search.wait().move
            uci = choose_move(analysis_from_info(board, lines), loss_budget)
            if uci is None and best_move is not None:
                uci = best_move.uci()
        if uci is None:
            raise EngineSearchTimeoutError("engine returned no move")
        return uci

    def analyse(self, board: chess.Board, search_time: float, multipv: int) -> PositionAnalysis:
        # The skill level stays as configured: an analysis must never change how
        # the same worker plays its next move.
        infos = self._engine.analyse(board, chess.engine.Limit(time=search_time), multipv=multipv)
        return analysis_from_info(board, list(infos) if isinstance(infos, list) else [infos])

    def close(self) -> None:
        self._engine.close()


def _last_completed_lines(infos: Iterable[chess.engine.InfoDict], multipv: int) -> list[chess.engine.InfoDict]:
    completed: list[chess.engine.InfoDict] = []
    lines: list[chess.engine.InfoDict] = []
    for info in infos:
        depth = info.get("depth")
        if depth is None or "score" not in info or not info.get("pv"):
            continue
        rank = info.get("multipv", 1)
        if rank == 1:
            lines = []
        if rank != len(lines) + 1 or (lines and lines[0]["depth"] != depth):
            continue
        if info.get("upperbound") or info.get("lowerbound"):
            continue
        lines.append(info)
        if len(lines) == multipv:
            completed = lines
    return completed


def stockfish_factory(settings: Settings) -> ProcessFactory:
    def factory() -> EngineProcess:
        return StockfishProcess(
            path=str(settings.stockfish_path),
            threads=settings.engine_threads,
            hash_mb=settings.engine_hash_mb,
            skill_level=settings.engine_skill_level,
        )

    return factory


class _Worker:
    def __init__(self, index: int) -> None:
        self.index = index
        self._lock = threading.Lock()
        self._process: EngineProcess | None = None

    @property
    def is_ready(self) -> bool:
        return self._process is not None

    def spawn(self, factory: ProcessFactory) -> None:
        with self._lock:
            self._process = factory()

    def run(self, board: chess.Board, search_time: float, skill_level: int | None) -> str:
        with self._lock:
            return self._ready().best_move(board, search_time, level=skill_level)

    def analyse(
        self,
        board: chess.Board,
        search_time: float,
        multipv: int,
        skill_level: int,
    ) -> PositionAnalysis:
        with self._lock:
            process = self._ready()
            configure = getattr(process, "set_skill_level", None)
            if configure is not None:
                configure(skill_level)
            return process.analyse(board, search_time, multipv)

    def _ready(self) -> EngineProcess:
        process = self._process
        if process is None:
            raise EngineUnavailableError(f"worker {self.index} is not ready")
        return process

    def detach(self) -> EngineProcess | None:
        """Take the process out of rotation without waiting for a search still holding the lock."""
        process, self._process = self._process, None
        return process

    def close(self, process: EngineProcess) -> None:
        try:
            process.close()
        except Exception:  # noqa: BLE001 - a dead process must not break shutdown
            logger.warning("stockfish worker %s did not close cleanly", self.index, exc_info=True)


class StockfishPool:
    """Fixed number of workers, a bounded wait queue and a hard search deadline."""

    def __init__(self, settings: Settings, process_factory: ProcessFactory | None = None) -> None:
        self._settings = settings
        self._factory = process_factory or stockfish_factory(settings)
        self._workers = [_Worker(index) for index in range(settings.engine_pool_size)]
        self._idle: asyncio.Queue[_Worker] = asyncio.Queue()
        self._waiting = 0
        self._foreground_waiting = 0
        self._review_bg_active = 0
        self._review_bg_done = asyncio.Event()
        self._running = False
        self._background: set[asyncio.Task[None]] = set()

    @property
    def ready_workers(self) -> int:
        return sum(1 for worker in self._workers if worker.is_ready)

    @property
    def size(self) -> int:
        return len(self._workers)

    async def start(self) -> None:
        self._running = True
        for worker in self._workers:
            await self._spawn(worker)

    async def stop(self) -> None:
        self._running = False
        for task in list(self._background):
            task.cancel()
        if self._background:
            await asyncio.gather(*self._background, return_exceptions=True)
        self._background.clear()
        while not self._idle.empty():
            self._idle.get_nowait()
        for worker in self._workers:
            process = worker.detach()
            if process is not None:
                await run_in_threadpool(worker.close, process)

    async def best_move(
        self,
        board: chess.Board,
        search_time: float | None = None,
        skill_level: int | None = None,
    ) -> str:
        """Return the engine reply, or raise a controlled error well inside the Alice budget.

        `engine_move_deadline_seconds` bounds acquisition and search together, so
        waiting for a busy worker shortens the search instead of extending the turn.
        """
        deadline = self._settings.engine_move_deadline_seconds
        limit = min(search_time if search_time is not None else self._settings.engine_move_time_seconds, deadline)
        started = monotonic()
        worker = await self._acquire()
        remaining = deadline - (monotonic() - started)
        if remaining <= 0:
            self._idle.put_nowait(worker)
            raise EngineUnavailableError(f"no engine worker within {deadline} s")
        position = board.copy(stack=False)
        return await self._guarded(worker, remaining, partial(worker.run, position, min(limit, remaining), skill_level))

    async def analyse(
        self,
        board: chess.Board,
        search_time: float | None = None,
        candidates: int | None = None,
    ) -> PositionAnalysis:
        """Value a copy at the configured deterministic analysis strength."""
        deadline = self._settings.engine_analysis_deadline_seconds
        limit = min(search_time if search_time is not None else self._settings.engine_analysis_time_seconds, deadline)
        multipv = candidates if candidates is not None else self._settings.engine_analysis_candidates
        started = monotonic()
        # With more than one worker, analysis never consumes the last idle one:
        # a real move always has a process left to answer with.
        worker = await self._acquire(reserve_idle=1 if len(self._workers) > 1 else 0)
        remaining = deadline - (monotonic() - started)
        if remaining <= 0:
            self._idle.put_nowait(worker)
            raise EngineUnavailableError(f"no engine worker within {deadline} s")
        position = board.copy(stack=False)
        return await self._guarded(
            worker,
            remaining,
            partial(
                worker.analyse,
                position,
                min(limit, remaining),
                multipv,
                self._settings.engine_analysis_skill_level,
            ),
        )

    async def analyse_background(
        self,
        board: chess.Board,
        search_time: float | None = None,
        candidates: int | None = None,
    ) -> PositionAnalysis:
        """Run optional observation work when a worker is idle or only held by background review."""
        deadline = self._settings.engine_analysis_deadline_seconds
        limit = min(search_time if search_time is not None else self._settings.engine_analysis_time_seconds, deadline)
        multipv = candidates if candidates is not None else self._settings.engine_analysis_candidates
        started = monotonic()
        if self._idle.empty() and self._review_bg_active > 0 and self._waiting == 0:
            wait_limit = min(self._settings.engine_acquire_timeout_seconds, deadline)
            await self._wait_for_review_background(reserve_idle=0, timeout=wait_limit)
            if self._waiting > 0:
                raise EngineUnavailableError("engine workers are reserved for waiting moves")
        worker = await self._acquire(wait=False)
        remaining = deadline - (monotonic() - started)
        if remaining <= 0:
            self._idle.put_nowait(worker)
            raise EngineUnavailableError(f"no engine worker within {deadline} s")
        position = board.copy(stack=False)
        return await self._guarded(
            worker,
            remaining,
            partial(
                worker.analyse,
                position,
                min(limit, remaining),
                multipv,
                self._settings.engine_analysis_skill_level,
            ),
        )

    async def analyse_review(
        self,
        board: chess.Board,
        search_time: float | None = None,
        candidates: int | None = None,
        deadline: float | None = None,
    ) -> PositionAnalysis:
        """Value a copy under the shorter post-game review profile."""
        effective_deadline = min(
            deadline if deadline is not None else self._settings.engine_review_deadline_seconds,
            self._settings.engine_analysis_deadline_seconds,
        )
        limit = min(
            search_time if search_time is not None else self._settings.engine_review_time_seconds,
            effective_deadline,
        )
        multipv = candidates if candidates is not None else 1
        started = monotonic()
        worker = await self._acquire(
            reserve_idle=1 if len(self._workers) > 1 else 0,
            timeout=effective_deadline,
        )
        remaining = effective_deadline - (monotonic() - started)
        if remaining <= 0:
            self._idle.put_nowait(worker)
            raise EngineUnavailableError(f"no engine worker within {effective_deadline} s")
        position = board.copy(stack=False)
        return await self._guarded(
            worker,
            remaining,
            partial(
                worker.analyse,
                position,
                min(limit, remaining),
                multipv,
                self._settings.engine_analysis_skill_level,
            ),
        )

    async def analyse_review_background(
        self,
        board: chess.Board,
        search_time: float | None = None,
        candidates: int | None = None,
        deadline: float | None = None,
    ) -> PositionAnalysis:
        """Run low-priority background review only while spare capacity is idle.

        Always leaves at least one worker free for live moves and yields
        immediately whenever any request is already waiting or the pool has
        only one worker.
        """
        if len(self._workers) <= 1:
            raise EngineUnavailableError("background review requires more than one engine worker")
        if self._waiting > 0 or self._foreground_waiting > 0:
            raise EngineUnavailableError("engine pool has waiting requests")
        effective_deadline = min(
            deadline if deadline is not None else self._settings.engine_review_deadline_seconds,
            self._settings.engine_analysis_deadline_seconds,
        )
        limit = min(
            search_time if search_time is not None else self._settings.engine_review_time_seconds,
            effective_deadline,
        )
        multipv = candidates if candidates is not None else 1
        worker = await self._acquire(reserve_idle=1, wait=False)
        position = board.copy(stack=False)
        self._review_bg_active += 1
        self._review_bg_done.clear()
        try:
            return await self._guarded(
                worker,
                effective_deadline,
                partial(
                    worker.analyse,
                    position,
                    limit,
                    multipv,
                    self._settings.engine_analysis_skill_level,
                ),
            )
        finally:
            self._review_bg_active -= 1
            self._review_bg_done.set()

    async def _guarded(self, worker: _Worker, deadline: float, call: Callable[[], _T]) -> _T:
        """Await one blocking worker call; any failure takes the worker out of rotation."""
        try:
            result = await asyncio.wait_for(
                run_in_threadpool(call),
                timeout=deadline + _DEADLINE_GRACE_SECONDS,
            )
        except TimeoutError:
            self._damage(worker)
            raise EngineSearchTimeoutError(f"no result within {deadline} s") from None
        except asyncio.CancelledError:
            # The caller's deadline cancelled the await, but the search thread
            # keeps running and keeps the worker's lock, so the worker may not
            # return to the idle set; only a restart makes it usable again.
            self._damage(worker)
            raise
        except chess.engine.EngineError as error:
            # A dead or misbehaving process has to reach callers as the failure
            # they already handle, not as a native type that escapes the adapter.
            self._damage(worker)
            raise EngineUnavailableError(f"engine worker failed: {type(error).__name__}") from error
        except Exception:
            self._damage(worker)
            raise
        self._idle.put_nowait(worker)
        return result

    def _is_saturated(self) -> bool:
        return self._waiting + self._foreground_waiting >= len(self._workers)

    async def _wait_for_review_background(self, *, reserve_idle: int, timeout: float) -> None:
        """Briefly wait for low-priority background review to return its worker."""
        # Keep the shared waiter limit bounded and always leave a waiter slot for live moves.
        max_bg_waiters = max(1, len(self._workers) - 1)
        if self._is_saturated() or self._foreground_waiting >= max_bg_waiters:
            raise EngineUnavailableError("engine pool is saturated")
        deadline = monotonic() + timeout
        self._foreground_waiting += 1
        try:
            while self._running and self._review_bg_active > 0 and self._idle.qsize() <= reserve_idle:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return
                self._review_bg_done.clear()
                if self._review_bg_active == 0 or self._idle.qsize() > reserve_idle:
                    return
                try:
                    await asyncio.wait_for(self._review_bg_done.wait(), timeout=remaining)
                except TimeoutError:
                    return
        finally:
            self._foreground_waiting -= 1

    async def _acquire(self, reserve_idle: int = 0, wait: bool = True, timeout: float | None = None) -> _Worker:
        if not self._running:
            raise EngineUnavailableError("engine pool is not running")
        acquire_timeout = (
            min(self._settings.engine_acquire_timeout_seconds, timeout)
            if timeout is not None
            else self._settings.engine_acquire_timeout_seconds
        )
        if reserve_idle and self._idle.qsize() <= reserve_idle:
            if wait and self._review_bg_active > 0:
                await self._wait_for_review_background(reserve_idle=reserve_idle, timeout=acquire_timeout)
            if not self._running:
                raise EngineUnavailableError("engine pool is not running")
            if self._idle.qsize() <= reserve_idle:
                raise EngineUnavailableError("engine workers are reserved for moves")
        try:
            return self._idle.get_nowait()
        except asyncio.QueueEmpty:
            if not wait:
                raise EngineUnavailableError("no engine worker is immediately idle") from None
        # Bounded queue: past one waiter per worker across all waiters, fail immediately.
        if self._is_saturated():
            raise EngineUnavailableError("engine pool is saturated")
        self._waiting += 1
        try:
            return await asyncio.wait_for(self._idle.get(), timeout=acquire_timeout)
        except TimeoutError:
            raise EngineUnavailableError(f"no engine worker within {acquire_timeout} s") from None
        finally:
            self._waiting -= 1

    async def _spawn(self, worker: _Worker) -> bool:
        try:
            await run_in_threadpool(worker.spawn, self._factory)
        except Exception:  # noqa: BLE001 - a missing binary must not stop the application
            logger.warning("stockfish worker %s failed to start", worker.index, exc_info=True)
            return False
        self._idle.put_nowait(worker)
        return True

    def _damage(self, worker: _Worker) -> None:
        """Take the worker out of rotation; it returns to the idle set only once respawned."""
        process = worker.detach()
        if not self._running:
            return
        task = asyncio.create_task(self._restart(worker, process))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _restart(self, worker: _Worker, process: EngineProcess | None) -> None:
        if process is not None:
            await run_in_threadpool(worker.close, process)
        while self._running:
            if await self._spawn(worker):
                return
            await asyncio.sleep(self._settings.engine_restart_delay_seconds)
