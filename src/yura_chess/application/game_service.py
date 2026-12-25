"""The chess lifecycle: every request is owner-checked, idempotent and resumable.

A turn spans two short transactions with the engine search strictly between them:

* **A** — verify owner, revision and replay key, apply the player's move and
  record the debt for the engine reply (`pending_engine_turn`).
* the search runs with no database transaction open;
* **B** — verify owner, revision and pending token, apply the engine reply and
  store the final response atomically with it.

A repeat of a request either returns the response stored by B or resumes the
debt recorded by A. The player's move is never applied twice.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, replace
from datetime import date
from enum import StrEnum
from typing import Literal, Protocol

import chess
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.domain.game import MAX_SKILL_LEVEL, EngineSettings, GameMode, GameState, GameStatus, PlayerColor
from yura_chess.domain.preferences import PlayerPreferences
from yura_chess.domain.results import (
    GameEnd,
    GameOutcome,
    PlayerRecord,
    TurnResult,
    TurnStatus,
    automatic_outcome,
    claimable_draw,
    final_outcome,
)
from yura_chess.engine.stockfish import EngineSearchTimeoutError, EngineUnavailableError
from yura_chess.storage.database import run_transaction_with_deadlock_retry, session_scope
from yura_chess.storage.feedback_repository import FeedbackRepository
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.models import RequestReplayRow
from yura_chess.storage.preferences_repository import PreferencesRepository
from yura_chess.storage.usage_repository import UsageRepository
from yura_chess.storage.usage_repository import request_key as usage_request_key

logger = logging.getLogger(__name__)

# A level change is not a turn, so nothing may later resume it as one.
_LEVEL_CHANGE_KIND = "level_change"


class MoveSearch(Protocol):
    """The engine capability this service needs; `StockfishPool` satisfies it."""

    async def best_move(
        self,
        board: chess.Board,
        search_time: float | None = None,
        skill_level: int | None = None,
    ) -> str: ...


class PlayerMoveObserver(Protocol):
    """Notified after a player move is committed without delaying the reply.

    It runs with no transaction open and must never raise: what it records is a
    cache, while the turn it watches has already happened.
    """

    async def observe_player_move(self, owner_key: str, state: GameState, ply: int, move_uci: str) -> None: ...


class LevelChangeStatus(StrEnum):
    APPLIED = "applied"
    UNCHANGED = "unchanged"
    NEXT_GAME = "next_game"
    # The engine owes a move, including the opening one it makes for a black player.
    ENGINE_TO_MOVE = "engine_to_move"
    GAME_OVER = "game_over"


@dataclass(frozen=True, slots=True)
class LevelChange:
    """What one request did to the engine's strength, and the state it left behind."""

    status: LevelChangeStatus
    level: int
    game_id: str
    revision: int

    @classmethod
    def from_state(cls, status: LevelChangeStatus, level: int, state: GameState) -> LevelChange:
        return cls(status=status, level=level, game_id=state.id, revision=state.revision)

    def to_payload(self) -> str:
        return json.dumps(
            {
                "kind": _LEVEL_CHANGE_KIND,
                "status": self.status.value,
                "level": self.level,
                "game_id": self.game_id,
                "revision": self.revision,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )


@dataclass(frozen=True, slots=True)
class RequestContext:
    """The composite replay key plus the fingerprint of the significant fields."""

    skill_id: str
    session_id: str
    message_id: str
    fingerprint: str
    is_new_session: bool = False
    timezone: str | None = None
    traffic_source: Literal["real", "test"] = "real"


def _preferred_skill_level(session: Session, preferences: PlayerPreferences, default: int) -> int:
    if preferences.engine_skill_level is not None:
        return preferences.engine_skill_level
    previous = GameRepository(session).latest_engine_skill_level(preferences.owner_key)
    return previous if previous is not None else default


def select_game_engine(
    session: Session,
    owner_key: str,
    engine: EngineSettings,
    *,
    requested_level: int | None = None,
    level_increase: int = 0,
) -> EngineSettings:
    preferences = PreferencesRepository(session)
    profile = preferences.load(owner_key, for_update=True)
    level = requested_level
    if level is None:
        level = _preferred_skill_level(session, profile, engine.skill_level)
    level = min(MAX_SKILL_LEVEL, level + level_increase)
    if level != profile.engine_skill_level:
        preferences.save(replace(profile, engine_skill_level=level))
    return replace(engine, skill_level=level)


class GameService:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        engine: MoveSearch,
        observer: PlayerMoveObserver | None = None,
        default_engine: EngineSettings | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._engine = engine
        self._observer = observer
        self._default_engine = default_engine or EngineSettings()
        self._background: set[asyncio.Task[None]] = set()

    async def start_game(
        self,
        owner_key: str,
        request: RequestContext,
        player_color: PlayerColor = PlayerColor.WHITE,
        engine: EngineSettings | None = None,
        mode: GameMode = GameMode.GAME,
        *,
        level_increase: int = 0,
        move_time_ms: int | None = None,
    ) -> TurnResult:
        """Create a game; when the player takes Black the engine opens the position."""

        def prepare(session: Session) -> GameState | TurnResult:
            repository = GameRepository(session)
            replay, created = self._claim(repository, request, owner_key)
            if created:
                template = engine or self._default_engine
                if move_time_ms is not None:
                    template = replace(template, move_time_ms=move_time_ms)
                selected = select_game_engine(
                    session,
                    owner_key,
                    template,
                    requested_level=engine.skill_level if engine is not None else None,
                    level_increase=level_increase,
                )
                repository.resign_active_games(owner_key)
                state = repository.create_game(owner_key, player_color, selected, mode=mode)
                replay.game_id = state.id
            else:
                # A retried start must reuse the game the first delivery created.
                if replay.response_payload is not None:
                    return TurnResult.from_payload(replay.response_payload)
                if replay.game_id is None:
                    raise LookupError("claimed start request has neither a response nor a game")
                state = repository.load(replay.game_id, owner_key)
            if not self._engine_to_move(state):
                return self._finalize(repository, replay, TurnResult.from_state(state, TurnStatus.OK))
            return state

        prepared = run_transaction_with_deadlock_retry(self._session_factory, prepare)
        if isinstance(prepared, TurnResult):
            return prepared
        state = prepared
        # The engine opens: the debt is owed by the position, not by a pending row.
        pending = state.pending_engine_turn
        return await self._play_engine_move(
            owner_key,
            state,
            token=pending.token if pending else None,
            player_move=pending.player_move_uci if pending else None,
            request=request,
            settles_owed_reply=pending is not None,
        )

    async def continue_game(self, owner_key: str, game_id: str, request: RequestContext) -> TurnResult:
        """Report the position, resuming an engine reply that a previous request left owed."""
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            state = repository.load(game_id, owner_key)
            replay, created = self._claim(repository, request, owner_key, game_id)
            if not created and replay.response_payload is not None:
                return TurnResult.from_payload(replay.response_payload)
            if not self._engine_to_move(state):
                return self._finalize(repository, replay, TurnResult.from_state(state, TurnStatus.OK))
            pending = state.pending_engine_turn
        return await self._play_engine_move(
            owner_key,
            state,
            token=pending.token if pending else None,
            player_move=pending.player_move_uci if pending else None,
            request=request,
            settles_owed_reply=pending is not None,
        )

    def load_game(self, owner_key: str, game_id: str) -> GameState:
        """Load the current owner-scoped state without claiming or mutating a request."""
        with session_scope(self._session_factory) as session:
            return GameRepository(session).load(game_id, owner_key)

    def find_latest_active_game(self, owner_key: str) -> GameState | None:
        """Find the unfinished game most recently advanced by this player."""
        with session_scope(self._session_factory) as session:
            return GameRepository(session).find_latest_active(owner_key)

    def find_latest_game(self, owner_key: str) -> GameState | None:
        """Find the most recent game of this player, finished ones included."""
        with session_scope(self._session_factory) as session:
            return GameRepository(session).find_latest(owner_key)

    def find_latest_finished_game(self, owner_key: str) -> GameState | None:
        """Find the latest game that can be reviewed."""
        with session_scope(self._session_factory) as session:
            return GameRepository(session).find_latest_finished(owner_key)

    def preferred_skill_level(self, owner_key: str) -> int:
        with session_scope(self._session_factory) as session:
            profile = PreferencesRepository(session).load(owner_key)
            return _preferred_skill_level(session, profile, self._default_engine.skill_level)

    def player_record(self, owner_key: str) -> PlayerRecord:
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            games = repository.find_played_out(owner_key)
            moves = repository.player_move_count(owner_key)
        wins = losses = draws = 0
        strongest_win: int | None = None
        for game in games:
            outcome = final_outcome(game)
            if outcome is None:
                continue
            if outcome.winner is None:
                draws += 1
            elif outcome.winner is game.player_color:
                wins += 1
                strongest_win = max(strongest_win or 0, game.engine.skill_level)
            else:
                losses += 1
        return PlayerRecord(wins, losses, draws, strongest_win, moves)

    def request_was_seen(self, owner_key: str, request: RequestContext) -> bool:
        """Check a replay key before conversation-only behavior can bypass it."""
        with session_scope(self._session_factory) as session:
            return GameRepository(session).request_was_seen(
                request.skill_id,
                request.session_id,
                request.message_id,
                request.fingerprint,
                owner_key,
            )

    def cached_alice_response(self, owner_key: str, request: RequestContext) -> str | None:
        with session_scope(self._session_factory) as session:
            replay = GameRepository(session).get_request_replay(
                request.skill_id,
                request.session_id,
                request.message_id,
                request.fingerprint,
                owner_key,
            )
            return replay.alice_response_payload if replay is not None else None

    def store_alice_response(
        self,
        owner_key: str,
        request: RequestContext,
        response_payload: str,
        game_id: str | None,
        review_requested: bool = False,
    ) -> str:
        return self.store_alice_response_with_prompts(
            owner_key,
            request,
            response_payload,
            game_id,
            review_requested=review_requested,
        )

    def store_alice_response_with_review_prompt(
        self,
        owner_key: str,
        request: RequestContext,
        response_payload: str,
        prompted_response_payload: str,
        game_id: str | None,
    ) -> bool:
        chosen = self.store_alice_response_with_prompts(
            owner_key,
            request,
            response_payload,
            game_id,
            review_prompt_payload=prompted_response_payload,
        )
        return chosen == prompted_response_payload

    def store_alice_response_with_prompts(
        self,
        owner_key: str,
        request: RequestContext,
        base_payload: str,
        game_id: str | None,
        *,
        review_requested: bool = False,
        review_prompt_payload: str | None = None,
        daily_nudge_payload: str | None = None,
        daily_nudge_placement: str | None = None,
        today_msk: date | None = None,
        today_daily_id: str | None = None,
        fallback_payload: str | None = None,
    ) -> str:
        """Atomically choose and persist one Alice response without overwriting a rival delivery."""
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            replay, _ = self._claim(repository, request, owner_key, game_id)
            existing = repository.read_locked_alice_response(
                request.skill_id,
                request.session_id,
                request.message_id,
            )
            if existing is not None:
                return existing
            request_key = usage_request_key(request.skill_id, request.session_id, request.message_id)
            if review_requested:
                FeedbackRepository(session).record_prompt(owner_key, request_key, "requested")
            chosen = base_payload
            usage = UsageRepository(session)
            if review_prompt_payload is not None and usage.claim_review_prompt(owner_key):
                FeedbackRepository(session).record_prompt(owner_key, request_key, "automatic")
                chosen = review_prompt_payload
            elif (
                daily_nudge_payload is not None
                and daily_nudge_placement is not None
                and today_msk is not None
                and today_daily_id is not None
                and usage.claim_daily_nudge(
                    owner_key,
                    today_msk,
                    today_daily_id,
                    request_key,
                    daily_nudge_placement,
                )
            ):
                chosen = daily_nudge_payload
            elif fallback_payload is not None:
                chosen = fallback_payload
            return repository.store_alice_response(replay, chosen, game_id)

    def set_level(self, owner_key: str, game_id: str, skill_level: int, request: RequestContext) -> LevelChange:
        def change_level(session: Session) -> LevelChange:
            repository = GameRepository(session)
            preferences = PreferencesRepository(session)
            profile = preferences.load(owner_key, for_update=True)
            replay, created = self._claim(repository, request, owner_key)
            if not created:
                stored = _stored_level_change(replay)
                if stored is not None:
                    return stored
            state = repository.load(game_id, owner_key)
            if state.status is not GameStatus.ACTIVE:
                change = LevelChange.from_state(LevelChangeStatus.NEXT_GAME, skill_level, state)
            elif self._engine_to_move(state):
                # A revision bump now would make the running search abandon its move.
                change = LevelChange.from_state(LevelChangeStatus.ENGINE_TO_MOVE, state.engine.skill_level, state)
            elif state.engine.skill_level == skill_level:
                change = LevelChange.from_state(LevelChangeStatus.UNCHANGED, skill_level, state)
            else:
                updated = repository.set_engine_level(game_id, owner_key, state.revision, skill_level)
                change = LevelChange.from_state(LevelChangeStatus.APPLIED, skill_level, updated)
            if change.status is not LevelChangeStatus.ENGINE_TO_MOVE and skill_level != profile.engine_skill_level:
                preferences.save(replace(profile, engine_skill_level=skill_level))
            repository.store_response(replay, change.to_payload())
            return change

        return run_transaction_with_deadlock_retry(self._session_factory, change_level)

    def replayed_level_change(self, owner_key: str, request: RequestContext) -> LevelChange | None:
        """Return an exact stored level answer before routing can reinterpret it."""
        with session_scope(self._session_factory) as session:
            replay = GameRepository(session).get_request_replay(
                request.skill_id,
                request.session_id,
                request.message_id,
                request.fingerprint,
                owner_key,
            )
            return _stored_level_change(replay) if replay is not None else None

    async def resume_request(self, owner_key: str, request: RequestContext) -> TurnResult | None:
        """Resume a claimed turn before state-dependent speech routing can reinterpret it."""
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            replay = repository.get_request_replay(
                request.skill_id,
                request.session_id,
                request.message_id,
                request.fingerprint,
                owner_key,
            )
            if replay is None or replay.alice_response_payload is not None:
                return None
            if replay.response_payload is not None:
                return TurnResult.from_payload(replay.response_payload)
            if replay.game_id is None:
                return None
            state = repository.load(replay.game_id, owner_key)
            if not self._engine_to_move(state):
                return self._finalize(repository, replay, TurnResult.from_state(state, TurnStatus.OK))
            pending = state.pending_engine_turn
        # This request never answered, so nothing has named the move yet: the retry
        # of a timed-out move still owes the player the confirmation of it.
        return await self._play_engine_move(
            owner_key,
            state,
            pending.token if pending else None,
            pending.player_move_uci if pending else None,
            request,
        )

    async def play_move(
        self,
        owner_key: str,
        game_id: str,
        move_uci: str,
        request: RequestContext,
    ) -> TurnResult:
        terminal_result: TurnResult | None = None
        token: str | None = None
        player_move: str | None = None
        owed = False
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            state = repository.load(game_id, owner_key)
            replay, created = self._claim(repository, request, owner_key, game_id)
            if not created and replay.response_payload is not None:
                return TurnResult.from_payload(replay.response_payload)

            # Which ply the optional observer is owed. Re-observation is safe:
            # checkpoints are idempotent, and a retry may be the first request
            # that survives long enough to schedule it.
            observed: int | None = None
            if self._engine_to_move(state):
                # An earlier move of this game is still owed an answer. Resume it
                # rather than push a second move onto the same position.
                pending = state.pending_engine_turn
                token = pending.token if pending else None
                player_move = pending.player_move_uci if pending else None
                observed = len(state.moves) - 1 if player_move is not None else None
                owed = player_move is not None
            else:
                if state.status is not GameStatus.ACTIVE:
                    return self._finalize(
                        repository, replay, TurnResult.from_state(state, TurnStatus.GAME_ALREADY_FINISHED)
                    )
                board = state.board()
                rejection = self._reject_move(state, board, move_uci)
                if rejection is not None:
                    return self._finalize(repository, replay, rejection)

                board.push(chess.Move.from_uci(move_uci))
                outcome = automatic_outcome(board)
                player_move = move_uci
                if outcome is not None:
                    # The player ended the game: there is no engine reply to owe.
                    state = repository.append_moves(
                        game_id, owner_key, state.revision, (move_uci,), status=GameStatus.FINISHED
                    )
                else:
                    token = str(uuid.uuid4())
                    state = repository.begin_engine_turn(game_id, owner_key, state.revision, move_uci, token)
                observed = len(state.moves) - 1
                assert state.last_player_move_at is not None
                UsageRepository(session).mark_player_move(
                    usage_request_key(request.skill_id, request.session_id, request.message_id),
                    owner_key,
                    state.last_player_move_at,
                )
                if outcome is not None:
                    result = TurnResult.from_state(
                        state, TurnStatus.GAME_OVER, board=board, player_move=move_uci, outcome=outcome
                    )
                    terminal_result = self._finalize(repository, replay, result)
        if terminal_result is not None:
            if player_move is not None and observed is not None:
                self._schedule_observe(owner_key, state, observed, player_move)
                await asyncio.sleep(0)
            return terminal_result
        if player_move is not None and observed is not None:
            self._schedule_observe(owner_key, state, observed, player_move)
        result = await self._play_engine_move(owner_key, state, token, player_move, request, owed)
        # Give a fast observer one event-loop turn to persist its checkpoint,
        # without waiting for slow analysis before answering Alice.
        await asyncio.sleep(0)
        return result

    async def resign(self, owner_key: str, game_id: str, request: RequestContext) -> TurnResult:
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            state = repository.load(game_id, owner_key)
            replay, created = self._claim(repository, request, owner_key, game_id)
            if not created and replay.response_payload is not None:
                return TurnResult.from_payload(replay.response_payload)
            if state.status is not GameStatus.ACTIVE:
                return self._finalize(
                    repository, replay, TurnResult.from_state(state, TurnStatus.GAME_ALREADY_FINISHED)
                )
            if state.pending_engine_turn is not None:
                # Resigning outranks the owed reply; drop the debt so nothing resumes it.
                state = repository.clear_pending_engine_turn(game_id, owner_key, state.revision)
            state = repository.append_moves(game_id, owner_key, state.revision, (), status=GameStatus.RESIGNED)
            winner = PlayerColor.BLACK if state.player_color is PlayerColor.WHITE else PlayerColor.WHITE
            result = TurnResult.from_state(
                state, TurnStatus.GAME_OVER, outcome=GameOutcome(GameEnd.RESIGNATION, winner)
            )
            return self._finalize(repository, replay, result)

    async def claim_draw(self, owner_key: str, game_id: str, request: RequestContext) -> TurnResult:
        """The fifty-move and threefold draws apply only when the player demands them."""
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            state = repository.load(game_id, owner_key)
            replay, created = self._claim(repository, request, owner_key, game_id)
            if not created and replay.response_payload is not None:
                return TurnResult.from_payload(replay.response_payload)
            if state.status is not GameStatus.ACTIVE:
                return self._finalize(
                    repository, replay, TurnResult.from_state(state, TurnStatus.GAME_ALREADY_FINISHED)
                )
            end = claimable_draw(state.board())
            if end is None:
                return self._finalize(repository, replay, TurnResult.from_state(state, TurnStatus.DRAW_NOT_CLAIMABLE))
            if state.pending_engine_turn is not None:
                state = repository.clear_pending_engine_turn(game_id, owner_key, state.revision)
            state = repository.append_moves(game_id, owner_key, state.revision, (), status=GameStatus.FINISHED)
            result = TurnResult.from_state(state, TurnStatus.GAME_OVER, outcome=GameOutcome(end))
            return self._finalize(repository, replay, result)

    async def undo_turn(
        self,
        owner_key: str,
        game_id: str,
        request: RequestContext,
        full_moves: int = 1,
    ) -> TurnResult:
        """Take back complete player+engine turns, capped by available history."""
        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            state = repository.load(game_id, owner_key)
            replay, created = self._claim(repository, request, owner_key, game_id)
            if not created and replay.response_payload is not None:
                return TurnResult.from_payload(replay.response_payload)
            if state.pending_engine_turn is not None:
                return self._finalize(
                    repository,
                    replay,
                    TurnResult.from_state(state, TurnStatus.UNDO_REJECTED, detail="engine turn in progress"),
                )
            if state.status is not GameStatus.ACTIVE:
                return self._finalize(
                    repository, replay, TurnResult.from_state(state, TurnStatus.GAME_ALREADY_FINISHED)
                )
            player_plies = self._player_plies(state)
            if not player_plies:
                return self._finalize(
                    repository,
                    replay,
                    TurnResult.from_state(state, TurnStatus.UNDO_REJECTED, detail="nothing to take back"),
                )
            undone = min(max(full_moves, 1), len(player_plies))
            keep = player_plies[-undone]
            state = repository.truncate_moves(game_id, owner_key, state.revision, keep)
            return self._finalize(
                repository,
                replay,
                TurnResult.from_state(state, TurnStatus.OK, detail=str(undone)),
            )

    async def _observe(self, owner_key: str, state: GameState, ply: int, move_uci: str) -> None:
        """Let the observer value the move; its failure never costs the turn."""
        if self._observer is None:
            return
        try:
            await self._observer.observe_player_move(owner_key, state, ply, move_uci)
        except Exception:  # noqa: BLE001 - the move is already played and must stand
            logger.warning("player move observer failed for game %s ply %s", state.id, ply, exc_info=True)

    def _schedule_observe(self, owner_key: str, state: GameState, ply: int, move_uci: str) -> None:
        if self._observer is None:
            return
        task = asyncio.create_task(
            self._observe(owner_key, state, ply, move_uci),
            name=f"observe-player-move-{state.id}-{ply}",
        )
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _play_engine_move(
        self,
        owner_key: str,
        state: GameState,
        token: str | None,
        player_move: str | None,
        request: RequestContext,
        settles_owed_reply: bool = False,
    ) -> TurnResult:
        """Search with no transaction open, then settle the turn in transaction B."""
        try:
            engine_move = await self._engine.best_move(
                state.board(),
                state.engine.move_time_ms / 1000,
                skill_level=state.engine.skill_level,
            )
        except (EngineUnavailableError, EngineSearchTimeoutError) as error:
            # The debt stays recorded and no response is stored, so the next
            # request searches again instead of repeating the player's move.
            return TurnResult.from_state(
                state,
                TurnStatus.ENGINE_UNAVAILABLE,
                player_move=player_move,
                detail=type(error).__name__,
                settles_owed_reply=settles_owed_reply,
            )

        with session_scope(self._session_factory) as session:
            repository = GameRepository(session)
            replay, _ = self._claim(repository, request, owner_key, state.id)
            if replay.response_payload is not None:
                # A concurrent retry already settled this turn.
                return TurnResult.from_payload(replay.response_payload)
            current = repository.load(state.id, owner_key)
            if current.revision != state.revision:
                # Another writer moved the game on; report what is true now
                # instead of applying a reply computed for a stale position. The
                # replay still has to be finalized or the same delivery searches
                # again and can produce a different answer.
                if current.pending_engine_turn is not None:
                    result = TurnResult.from_state(
                        current,
                        TurnStatus.ENGINE_UNAVAILABLE,
                        player_move=player_move,
                        detail="position changed while the engine was searching",
                        settles_owed_reply=settles_owed_reply,
                    )
                else:
                    result = TurnResult.from_state(
                        current,
                        TurnStatus.OK if current.status is GameStatus.ACTIVE else TurnStatus.GAME_ALREADY_FINISHED,
                        player_move=player_move,
                        settles_owed_reply=settles_owed_reply,
                    )
                return self._finalize(repository, replay, result)

            board = current.board()
            move = _legal_move(board, engine_move)
            if move is None:
                logger.error(
                    "engine returned a move that is not legal here",
                    extra={"game": state.id, "engine_move": engine_move},
                )
                result = TurnResult.from_state(
                    current,
                    TurnStatus.ENGINE_UNAVAILABLE,
                    player_move=player_move,
                    detail="illegal engine move",
                    settles_owed_reply=settles_owed_reply,
                )
                return self._finalize(repository, replay, result)
            board.push(move)
            outcome = automatic_outcome(board)
            current = repository.finish_engine_turn(
                state.id,
                owner_key,
                current.revision,
                token,
                engine_move,
                status=GameStatus.FINISHED if outcome else None,
            )
            result = TurnResult.from_state(
                current,
                TurnStatus.GAME_OVER if outcome else TurnStatus.OK,
                board=board,
                player_move=player_move,
                engine_move=engine_move,
                outcome=outcome,
                settles_owed_reply=settles_owed_reply,
            )
            return self._finalize(repository, replay, result)

    @staticmethod
    def _claim(
        repository: GameRepository,
        request: RequestContext,
        owner_key: str,
        game_id: str | None = None,
    ) -> tuple[RequestReplayRow, bool]:
        return repository.record_request(
            request.skill_id,
            request.session_id,
            request.message_id,
            request.fingerprint,
            owner_key,
            game_id,
            request.traffic_source,
        )

    @staticmethod
    def _finalize(repository: GameRepository, replay: RequestReplayRow, result: TurnResult) -> TurnResult:
        repository.store_response(replay, result.to_payload(), result.game_id)
        return result

    @staticmethod
    def _engine_to_move(state: GameState) -> bool:
        if state.status is not GameStatus.ACTIVE:
            return False
        board = state.board()
        return board.turn != state.player_color.to_chess() and automatic_outcome(board) is None

    @staticmethod
    def _reject_move(state: GameState, board: chess.Board, move_uci: str) -> TurnResult | None:
        if board.turn != state.player_color.to_chess():
            return TurnResult.from_state(state, TurnStatus.NOT_PLAYER_TURN, board=board)
        try:
            move = chess.Move.from_uci(move_uci)
        except ValueError:
            return TurnResult.from_state(state, TurnStatus.ILLEGAL_MOVE, board=board, detail=move_uci)
        if move not in board.legal_moves:
            return TurnResult.from_state(state, TurnStatus.ILLEGAL_MOVE, board=board, detail=move_uci)
        return None

    @staticmethod
    def _player_plies(state: GameState) -> tuple[int, ...]:
        """Indexes of player moves; an undo keeps the prefix before its target."""
        player_moves_first = state.player_color.to_chess() == chess.Board(state.initial_fen).turn
        return tuple(ply for ply in range(len(state.moves)) if ((ply % 2 == 0) is player_moves_first))


def _stored_level_change(replay: RequestReplayRow) -> LevelChange | None:
    if replay.response_payload is None:
        return None
    try:
        payload = json.loads(replay.response_payload)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("kind") != _LEVEL_CHANGE_KIND:
        return None
    try:
        return LevelChange(
            status=LevelChangeStatus(payload["status"]),
            level=int(payload["level"]),
            game_id=str(payload["game_id"]),
            revision=int(payload["revision"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _legal_move(board: chess.Board, uci: str) -> chess.Move | None:
    try:
        move = chess.Move.from_uci(uci)
    except ValueError:
        return None
    return move if move in board.legal_moves else None
