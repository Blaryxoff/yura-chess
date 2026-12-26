"""Pool behaviour is verified with fake workers; the real binary is only used in smoke checks."""

import asyncio
import threading
from contextlib import nullcontext

import chess
import chess.engine
import pytest
from settings_fixtures import TEST_IDENTITY_SALT, UNREACHABLE_DATABASE_URL

from yura_chess.domain.analysis import PositionAnalysis
from yura_chess.domain.game import PlayerColor
from yura_chess.engine.stockfish import (
    EngineProcess,
    EngineSearchTimeoutError,
    EngineUnavailableError,
    StockfishPool,
)
from yura_chess.settings import Settings

pytestmark = pytest.mark.anyio


def engine_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "test",
        "database_url": UNREACHABLE_DATABASE_URL,
        "identity_salt": TEST_IDENTITY_SALT,
        "engine_pool_size": 2,
        "engine_acquire_timeout_seconds": 0.1,
        "engine_move_deadline_seconds": 0.2,
        "engine_move_time_seconds": 0.05,
        "engine_restart_delay_seconds": 0.01,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


class FakeProcess:
    """Records what the pool asked of it and can be told to block or fail."""

    def __init__(self, registry: "FakeRegistry") -> None:
        self.registry = registry
        self.closed = False

    def best_move(self, board: chess.Board, search_time: float, *, level: int | None = None) -> str:
        self.registry.searches.append(search_time)
        if self.registry.barrier is not None:
            self.registry.barrier.wait(timeout=2.0)
        if self.registry.block is not None:
            self.registry.block.wait(timeout=5.0)
        if self.registry.failure is not None:
            raise self.registry.failure
        return next(iter(board.legal_moves)).uci()

    def analyse(self, board: chess.Board, search_time: float, multipv: int) -> PositionAnalysis:
        self.registry.searches.append(search_time)
        return PositionAnalysis(fen=board.fen(), side_to_move=PlayerColor.WHITE, depth=1)

    def close(self) -> None:
        self.closed = True


class FakeRegistry:
    """Factory plus test switches shared by every process it hands out."""

    def __init__(self, spawn_error: Exception | None = None) -> None:
        self.processes: list[FakeProcess] = []
        self.searches: list[float] = []
        self.barrier: threading.Barrier | None = None
        self.block: threading.Event | None = None
        self.failure: Exception | None = None
        self.spawn_error = spawn_error

    def __call__(self) -> EngineProcess:
        if self.spawn_error is not None:
            raise self.spawn_error
        process = FakeProcess(self)
        self.processes.append(process)
        return process


async def test_pool_starts_two_independent_workers() -> None:
    registry = FakeRegistry()
    pool = StockfishPool(engine_settings(), registry)

    await pool.start()
    try:
        assert pool.ready_workers == 2
        assert len(registry.processes) == 2
    finally:
        await pool.stop()


async def test_two_users_are_served_concurrently() -> None:
    registry = FakeRegistry()
    registry.barrier = threading.Barrier(2)  # only two live workers can release it
    pool = StockfishPool(engine_settings(), registry)
    await pool.start()

    try:
        board = chess.Board()
        moves = await asyncio.gather(pool.best_move(board), pool.best_move(board))
    finally:
        await pool.stop()

    assert all(move in {m.uci() for m in chess.Board().legal_moves} for move in moves)


async def test_search_time_is_capped_by_the_deadline() -> None:
    registry = FakeRegistry()
    pool = StockfishPool(engine_settings(engine_move_deadline_seconds=0.2), registry)
    await pool.start()

    try:
        await pool.best_move(chess.Board(), search_time=5.0)
    finally:
        await pool.stop()

    # Acquiring the worker is spent from the same budget, so the cap is a ceiling.
    assert len(registry.searches) == 1
    assert 0.15 < registry.searches[0] <= 0.2


async def test_saturated_pool_fails_fast_without_queueing() -> None:
    registry = FakeRegistry()
    registry.block = threading.Event()
    pool = StockfishPool(engine_settings(engine_pool_size=1), registry)
    await pool.start()

    board = chess.Board()
    busy = asyncio.create_task(pool.best_move(board))
    await asyncio.sleep(0.05)
    try:
        with pytest.raises(EngineUnavailableError):
            await pool.best_move(board)
    finally:
        registry.block.set()
        await busy
        await pool.stop()


async def test_search_timeout_restarts_only_the_damaged_worker() -> None:
    registry = FakeRegistry()
    registry.block = threading.Event()
    pool = StockfishPool(engine_settings(engine_pool_size=2), registry)
    await pool.start()

    try:
        with pytest.raises(EngineSearchTimeoutError):
            await pool.best_move(chess.Board())
        registry.block.set()
        registry.block = None
        for _ in range(200):
            if pool.ready_workers == 2:
                break
            await asyncio.sleep(0.01)
        assert pool.ready_workers == 2
        assert len(registry.processes) == 3  # the timed-out worker was respawned, its peer was not
    finally:
        registry.block = None
        await pool.stop()


async def test_a_dead_process_is_replaced_and_the_error_surfaces() -> None:
    registry = FakeRegistry()
    registry.failure = RuntimeError("engine process terminated")
    pool = StockfishPool(engine_settings(engine_pool_size=1), registry)
    await pool.start()

    try:
        with pytest.raises(RuntimeError, match="terminated"):
            await pool.best_move(chess.Board())
        registry.failure = None
        for _ in range(200):
            if pool.ready_workers == 1:
                break
            await asyncio.sleep(0.01)
        assert pool.ready_workers == 1
        assert await pool.best_move(chess.Board())
    finally:
        await pool.stop()


async def test_a_crashed_process_surfaces_as_the_error_callers_handle() -> None:
    registry = FakeRegistry()
    registry.failure = chess.engine.EngineTerminatedError("engine process died")
    pool = StockfishPool(engine_settings(engine_pool_size=1), registry)
    await pool.start()

    try:
        with pytest.raises(EngineUnavailableError):
            await pool.best_move(chess.Board())
    finally:
        registry.failure = None
        await pool.stop()


async def test_a_cancelled_search_does_not_leak_the_worker() -> None:
    registry = FakeRegistry()
    registry.block = threading.Event()
    pool = StockfishPool(engine_settings(engine_pool_size=1), registry)
    await pool.start()

    try:
        search = asyncio.ensure_future(pool.best_move(chess.Board()))
        await asyncio.sleep(0.05)
        search.cancel()
        with pytest.raises(asyncio.CancelledError):
            await search
        registry.block.set()
        registry.block = None
        for _ in range(200):
            if pool.ready_workers == 1:
                break
            await asyncio.sleep(0.01)
        assert pool.ready_workers == 1
        assert await pool.best_move(chess.Board())
    finally:
        if registry.block is not None:
            registry.block.set()
        registry.block = None
        await pool.stop()


async def test_a_missing_binary_leaves_the_application_startable() -> None:
    registry = FakeRegistry(spawn_error=FileNotFoundError("/usr/games/stockfish"))
    pool = StockfishPool(engine_settings(), registry)
    await pool.start()

    try:
        assert pool.ready_workers == 0
        with pytest.raises(EngineUnavailableError):
            await pool.best_move(chess.Board())
    finally:
        await pool.stop()


async def test_shutdown_closes_every_process_and_refuses_new_searches() -> None:
    registry = FakeRegistry()
    pool = StockfishPool(engine_settings(), registry)
    await pool.start()
    await pool.stop()

    assert [process.closed for process in registry.processes] == [True, True]
    assert pool.ready_workers == 0
    with pytest.raises(EngineUnavailableError):
        await pool.best_move(chess.Board())


async def test_spoken_level_controls_the_uci_search_and_the_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    board = chess.Board()
    calls: list[tuple[str, chess.engine.Limit, int, int | None]] = []
    skills: list[int] = []

    def line(uci: str, score: int, rank: int, depth: int = 3, **bounds: bool) -> chess.engine.InfoDict:
        return {
            "pv": [chess.Move.from_uci(uci)],
            "score": chess.engine.PovScore(chess.engine.Cp(score), chess.WHITE),
            "depth": depth,
            "multipv": rank,
            **bounds,
        }

    class Search(list[chess.engine.InfoDict]):
        def wait(self) -> chess.engine.BestMove:
            return chess.engine.BestMove(chess.Move.from_uci("e2e4"), None)

    class UciEngine:
        def configure(self, options: dict[str, int]) -> None:
            skills.append(options["Skill Level"])

        def analysis(self, position: chess.Board, limit: chess.engine.Limit, *, multipv: int) -> nullcontext[Search]:
            calls.append(("analyse", limit, skills[-1], multipv))
            return nullcontext(
                Search(
                    [
                        line("e2e4", 40, 1),
                        line("d2d4", 30, 2),
                        line("g1h3", -120, 3),
                        line("a2a4", -1000, 4),
                        line("a2a3", -1010, 5),
                        line("b2b3", -1020, 6),
                        line("b2b4", -1030, 7),
                        line("c2c4", -1040, 8),
                        line("e2e4", 50, 1, depth=4),
                        line("g2g4", -140, 2, depth=4, lowerbound=True),
                        line("h2h4", -160, 3, depth=3),
                    ]
                )
            )

        def play(self, position: chess.Board, limit: chess.engine.Limit) -> chess.engine.PlayResult:
            calls.append(("play", limit, skills[-1], None))
            return chess.engine.PlayResult(chess.Move.from_uci("e2e4"), None)

        def close(self) -> None:
            pass

    monkeypatch.setattr(chess.engine.SimpleEngine, "popen_uci", lambda path: UciEngine())
    pool = StockfishPool(
        engine_settings(engine_pool_size=1, engine_move_time_seconds=0.19),
    )
    await pool.start()

    try:
        beginner = await pool.best_move(board, skill_level=0)
        advanced = await pool.best_move(board, search_time=0.12, skill_level=19)
        strongest = await pool.best_move(board, skill_level=20)
        plain = await pool.best_move(board)
    finally:
        await pool.stop()

    assert calls == [
        ("analyse", chess.engine.Limit(time=0.18, depth=8), 20, 8),
        ("analyse", chess.engine.Limit(time=0.12, depth=8), 20, 8),
        ("play", chess.engine.Limit(time=0.19), 20, None),
        ("play", chess.engine.Limit(time=0.19), 5, None),
    ]
    assert beginner == "g1h3"
    assert advanced == strongest == plain == "e2e4"


async def test_review_background_reserves_a_live_worker_while_training_background_still_runs() -> None:
    registry = FakeRegistry()
    registry.block = threading.Event()
    pool = StockfishPool(
        engine_settings(
            engine_pool_size=2,
            engine_review_time_seconds=0.12,
            engine_review_deadline_seconds=0.5,
        ),
        registry,
    )
    await pool.start()

    try:
        # Both workers idle: review background succeeds and uses review search time / multipv=1.
        registry.block.set()
        registry.block = None
        idle_result = await pool.analyse_review_background(chess.Board())
        assert idle_result.depth == 1
        assert registry.searches[-1] == 0.12

        # Hold worker 1 on a live best_move: only 1 worker remains idle.
        registry.block = threading.Event()
        live_move = asyncio.create_task(pool.best_move(chess.Board()))
        await asyncio.sleep(0.05)

        # Background review MUST yield so the remaining worker stays free for another live move.
        with pytest.raises(EngineUnavailableError):
            await pool.analyse_review_background(chess.Board())

        # Foreground review also reserves the last idle worker for live moves.
        with pytest.raises(EngineUnavailableError):
            await pool.analyse_review(chess.Board())

        # TrainingService's analyse_background STILL runs on the second worker when 1 worker is busy!
        registry.block.set()
        registry.block = None
        await live_move

        # Verify waiting live request also blocks background review immediately.
        pool._waiting = 1
        try:
            with pytest.raises(EngineUnavailableError):
                await pool.analyse_review_background(chess.Board())
        finally:
            pool._waiting = 0
    finally:
        if registry.block is not None:
            registry.block.set()
        registry.block = None
        await pool.stop()


async def test_review_background_is_disabled_on_single_worker_pool_while_foreground_review_works() -> None:
    registry = FakeRegistry()
    pool = StockfishPool(
        engine_settings(
            engine_pool_size=1,
            engine_review_time_seconds=0.12,
            engine_review_deadline_seconds=0.5,
        ),
        registry,
    )
    await pool.start()

    try:
        with pytest.raises(EngineUnavailableError):
            await pool.analyse_review_background(chess.Board())
        result = await pool.analyse_review(chess.Board())
        assert result.depth == 1
        assert registry.searches[-1] == 0.12
    finally:
        await pool.stop()


async def test_training_analyse_background_works_while_one_of_two_workers_handles_best_move() -> None:
    """Keeping analyse_background unreserved preserves TrainingService.observe_player_move."""
    started_move = threading.Event()
    release_move = threading.Event()

    class SplitProcess:
        def best_move(self, board: chess.Board, search_time: float, *, level: int | None = None) -> str:
            started_move.set()
            release_move.wait(timeout=2.0)
            return next(iter(board.legal_moves)).uci()

        def analyse(self, board: chess.Board, search_time: float, multipv: int) -> PositionAnalysis:
            move = next(iter(board.legal_moves)).uci()
            from yura_chess.domain.analysis import MoveCandidate, Score
            from yura_chess.domain.game import PlayerColor

            side = PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK
            return PositionAnalysis(
                fen=board.fen(),
                side_to_move=side,
                depth=6,
                candidates=(MoveCandidate(move=move, score=Score(centipawns=10)),),
            )

        def close(self) -> None:
            pass

    pool = StockfishPool(engine_settings(engine_pool_size=2), SplitProcess)
    await pool.start()
    try:
        live = asyncio.create_task(pool.best_move(chess.Board()))
        await asyncio.to_thread(started_move.wait, 2.0)

        # Training observer uses worker 2 while live best_move holds worker 1.
        observed = await pool.analyse_background(chess.Board())
        assert observed.best is not None
        # Background review still refuses because only worker 2 is idle.
        with pytest.raises(EngineUnavailableError):
            await pool.analyse_review_background(chess.Board())

        release_move.set()
        assert await live
    finally:
        release_move.set()
        await pool.stop()


async def test_foreground_analysis_and_training_observer_take_priority_over_review_background() -> None:
    """Both arrival orders: background review yields its worker to interactive analysis and training observer."""
    bg_started = threading.Event()
    bg_release = threading.Event()
    move_started = threading.Event()
    move_release = threading.Event()
    analyse_calls = 0

    class PriorityProcess:
        def best_move(self, board: chess.Board, search_time: float, *, level: int | None = None) -> str:
            move_started.set()
            move_release.wait(timeout=2.0)
            return next(iter(board.legal_moves)).uci()

        def analyse(self, board: chess.Board, search_time: float, multipv: int) -> PositionAnalysis:
            nonlocal analyse_calls
            analyse_calls += 1
            if search_time == 0.12 and not bg_started.is_set():
                bg_started.set()
                bg_release.wait(timeout=2.0)
            move = next(iter(board.legal_moves)).uci()
            from yura_chess.domain.analysis import MoveCandidate, Score
            from yura_chess.domain.game import PlayerColor

            side = PlayerColor.WHITE if board.turn == chess.WHITE else PlayerColor.BLACK
            return PositionAnalysis(
                fen=board.fen(),
                side_to_move=side,
                depth=6,
                candidates=(MoveCandidate(move=move, score=Score(centipawns=15)),),
            )

        def close(self) -> None:
            pass

    pool = StockfishPool(
        engine_settings(
            engine_pool_size=2,
            engine_acquire_timeout_seconds=0.5,
            engine_review_time_seconds=0.12,
            engine_review_deadline_seconds=0.5,
        ),
        PriorityProcess,
    )
    await pool.start()
    try:
        # Order 1: review background starts first on worker 0; foreground analyse(B) and analyse_review(B) wait
        # for worker 0 to return instead of failing immediately, while blocking new background captures.
        bg_task = asyncio.create_task(pool.analyse_review_background(chess.Board()))
        await asyncio.to_thread(bg_started.wait, 2.0)

        fg_task = asyncio.create_task(pool.analyse(chess.Board()))
        await asyncio.sleep(0.03)
        # While foreground is waiting, a second background review is immediately rejected.
        with pytest.raises(EngineUnavailableError):
            await pool.analyse_review_background(chess.Board())

        bg_release.set()
        assert (await bg_task).best is not None
        assert (await fg_task).best is not None

        # Same for foreground analyse_review(B).
        bg_started.clear()
        bg_release.clear()
        bg_task2 = asyncio.create_task(pool.analyse_review_background(chess.Board()))
        await asyncio.to_thread(bg_started.wait, 2.0)

        fg_review = asyncio.create_task(pool.analyse_review(chess.Board()))
        await asyncio.sleep(0.03)
        bg_release.set()
        assert (await bg_task2).best is not None
        assert (await fg_review).best is not None

        # Order 2: review background on worker 0 + live best_move on worker 1 -> training analyse_background
        # waits for review background to finish and observes the move instead of dropping it.
        bg_started.clear()
        bg_release.clear()
        bg_task3 = asyncio.create_task(pool.analyse_review_background(chess.Board()))
        await asyncio.to_thread(bg_started.wait, 2.0)

        live_task = asyncio.create_task(pool.best_move(chess.Board()))
        await asyncio.to_thread(move_started.wait, 2.0)

        observer_task = asyncio.create_task(pool.analyse_background(chess.Board()))
        await asyncio.sleep(0.03)
        bg_release.set()
        assert (await bg_task3).best is not None
        assert (await observer_task).best is not None
        move_release.set()
        assert await live_task

        # Wait-queue bound under mixed load: with 2 workers and 1 held by background review,
        # 50 concurrent analyse() calls keep _foreground_waiting <= 1 (leaving a waiter slot
        # for live moves), the first best_move takes the reserved idle worker immediately, and
        # 3 more concurrent best_move calls never push _foreground_waiting + _waiting past 2.
        bg_started.clear()
        bg_release.clear()
        move_started.clear()
        move_release.clear()
        bg_hold = asyncio.create_task(pool.analyse_review_background(chess.Board()))
        await asyncio.to_thread(bg_started.wait, 2.0)

        burst = [asyncio.create_task(pool.analyse(chess.Board())) for _ in range(50)]
        await asyncio.sleep(0.03)
        assert pool._foreground_waiting == 1
        assert pool._waiting == 0

        # Hold the reserved worker with a live move, then send 3 more live moves.
        held_live = asyncio.create_task(pool.best_move(chess.Board()))
        await asyncio.to_thread(move_started.wait, 2.0)
        extra_moves = [asyncio.create_task(pool.best_move(chess.Board())) for _ in range(3)]
        await asyncio.sleep(0.03)
        assert pool._foreground_waiting + pool._waiting <= pool.size
        assert pool._waiting == 1

        bg_release.set()
        move_release.set()
        assert (await bg_hold).best is not None
        assert await held_live
        move_results = await asyncio.gather(*extra_moves, return_exceptions=True)
        assert sum(isinstance(r, EngineUnavailableError) for r in move_results) == 2
        results = await asyncio.gather(*burst, return_exceptions=True)
        rejected = [r for r in results if isinstance(r, EngineUnavailableError)]
        assert len(rejected) >= 49
        assert pool._foreground_waiting == 0
        assert pool._waiting == 0
    finally:
        bg_release.set()
        move_release.set()
        await pool.stop()
