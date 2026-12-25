"""Tactical puzzles, solved by voice, entirely beside the game.

A puzzle is a packaged position and the forced line that solves it, so nothing
here needs the engine and nothing here may touch a game row: the UCI history,
the revision and any pending engine turn belong to the game alone. The only rows
this service writes are the attempt it is walking through and the difficulty
profile that attempt leaves behind.

Solving is a sequence of absolute positions rather than increments: the attempt
stores how many moves of the line have been applied, so the board a request is
judged against is derived, never remembered. That alone is not replay-safe — a
re-delivered move would be judged against the position its own first delivery
created — so every request that would change an attempt first claims the replay
key, exactly as a hint does. A re-delivered request reads the attempt back and
says where it stands, and counts no mistake, hint or result twice.

A move that is not the recorded solution is answered, never played: only the
line itself moves the board on. The one exception is the alternative mate, which
the source line cannot record but which solves the puzzle just as well.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import chess
from sqlalchemy.orm import Session, sessionmaker

from yura_chess.application.command_router import PendingPuzzleAction, PuzzleQuestion, PuzzleRequest
from yura_chess.application.game_service import RequestContext
from yura_chess.domain.puzzle import (
    CLEAN_SOLVES_TO_PROMOTE,
    FAILURES_TO_DEMOTE,
    Puzzle,
    PuzzleAttempt,
    PuzzleAttemptStatus,
    PuzzleProfile,
    catalogue,
    daily_catalogue,
    daily_schedule,
)
from yura_chess.presentation.move_speech import PIECE_NAMES, SoundEvent, Speech, describe_move
from yura_chess.presentation.player_stats import solved_text, streak_text
from yura_chess.presentation.position_speech import read_board
from yura_chess.presentation.russian import plural_form
from yura_chess.storage.database import run_transaction_with_deadlock_retry, session_scope
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.models import RequestReplayRow
from yura_chess.storage.puzzle_repository import PuzzleRepository

# The same four escalating steps the trainer gives, counted per attempt.
MAX_PUZZLE_HINT = 4

_MORE = " Скажите «следующая задача» или «выйти из задач»."
_PRACTICE_DAILY_NUDGE = " Для тренировки скажите «следующая задача», а для мата в один ход — «задача дня»."
_DAILY_TRAINING_BRIDGE = " Для тренировки скажите «следующая задача»."


@dataclass(frozen=True, slots=True)
class OpenPuzzle:
    """The puzzle an owner is on and how far into its line they have come."""

    puzzle: Puzzle
    attempt: PuzzleAttempt

    @property
    def is_replay(self) -> bool:
        return ":" in self.attempt.puzzle_id and self.attempt.puzzle_id.startswith("r")

    def expired(self) -> bool:
        if ":" not in self.attempt.puzzle_id:
            return False
        day = _moscow_day()
        key = _replay_key(day) if self.is_replay else _daily_key(day)
        return self.attempt.puzzle_id != key

    def eligible_today(self) -> bool:
        return (
            not self.attempt.hints
            and ":" in self.attempt.puzzle_id
            and self.attempt.puzzle_id == _daily_key(_moscow_day())
        )

    def board(self) -> chess.Board:
        """The position as the player sees it right now."""
        board = chess.Board(self.puzzle.fen)
        for uci in self.puzzle.moves[: _applied(self.attempt.node)]:
            board.push(chess.Move.from_uci(uci))
        return board

    @property
    def last_move(self) -> str | None:
        """The move that led to the position the player is looking at."""
        applied = _applied(self.attempt.node)
        return self.puzzle.moves[applied - 1] if applied else None

    @property
    def expected(self) -> str:
        """The move the player has to find in that position."""
        return self.puzzle.moves[_applied(self.attempt.node)]


@dataclass(frozen=True, slots=True)
class PuzzleReply:
    speech: Speech
    # False once the attempt is over, so the conversation stops intercepting.
    active: bool
    sound: SoundEvent | None = None
    variant_speech: Speech | None = None
    # Non-None marks a metered daily-puzzle discovery nudge; None with a variant
    # marks a non-promotional suffix (e.g. reverse bridge after a daily solve).
    daily_placement: str | None = None


def _daily_puzzle(day: date) -> Puzzle:
    pool = daily_schedule()
    return pool[day.toordinal() % len(pool)]


def _daily_key(day: date) -> str:
    return f"{day:%Y%m%d}:{_daily_puzzle(day).id}"


def _replay_key(day: date) -> str:
    # A separate, dated slot keeps the scored attempt immutable, including during a replay.
    return f"r{day.toordinal()}:{_daily_puzzle(day).id}"


_EXPIRED = Speech.of("Новая задача уже доступна. Скажите «задача дня».")


def _previous_streak(repository: PuzzleRepository, owner: str, today: date) -> int:
    previous = repository.find_attempt(owner, _daily_key(today - timedelta(days=1)))
    return previous.streak if previous is not None and previous.status is PuzzleAttemptStatus.SOLVED else 0


_DAY_CREDIT = (
    "Уже {days} подряд!",
    "Ваша серия — {days}!",
    "Ещё один день! Теперь {days} подряд.",
    "Серия продлена до {total}!",
)


def _day_count(days: int) -> str:
    return f"{days} {plural_form(days, ('день', 'дня', 'дней'))}"


def _daily_praise(streak: int) -> str:
    if not streak:
        return ""
    milestones = {
        1: "Первый день засчитан!",
        3: "Три дня подряд!",
        7: "Целая неделя без подсказок!",
        14: "Две недели подряд!",
        30: "Тридцать дней без пропусков!",
        100: "Сто дней подряд! Браво!",
        365: "Целый год без пропусков!",
    }
    if streak in milestones:
        return f" {milestones[streak]}"
    credit = _DAY_CREDIT[(streak - 2) % len(_DAY_CREDIT)]
    unit = plural_form(streak, ("дня", "дней", "дней"))
    return " " + credit.format(days=_day_count(streak), total=f"{streak} {unit}")


def _current_streak(repository: PuzzleRepository, owner_key: str, today: date) -> int:
    current = repository.find_attempt(owner_key, _daily_key(today))
    if current and (current.status is PuzzleAttemptStatus.SOLVED or current.hints):
        return current.streak
    return _previous_streak(repository, owner_key, today)


def _moscow_day() -> date:
    return datetime.now(ZoneInfo("Europe/Moscow")).date()


class PuzzleService:
    """Run one owner's puzzle attempt; no game, and no engine, is involved."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        random_source: random.Random | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._random = random_source or random.Random()

    def personal_stats(self, owner_key: str) -> tuple[int, int]:
        """Return distinct solved positions and the current daily streak."""
        with session_scope(self._session_factory) as session:
            repository = PuzzleRepository(session)
            return repository.solved_count(owner_key), _current_streak(repository, owner_key, _moscow_day())

    def has_any_attempt(self, owner_key: str) -> bool:
        with session_scope(self._session_factory) as session:
            return PuzzleRepository(session).has_any_attempt(owner_key)

    def daily_nudge_state(self, owner_key: str) -> tuple[bool, int]:
        """Return ``(finished_today, live_streak)`` for a single Moscow date."""
        with session_scope(self._session_factory) as session:
            repository = PuzzleRepository(session)
            today = _moscow_day()
            current = repository.find_attempt(owner_key, _daily_key(today))
            finished = current is not None and current.status in {
                PuzzleAttemptStatus.SOLVED,
                PuzzleAttemptStatus.FAILED,
            }
            streak = 0 if finished else _current_streak(repository, owner_key, today)
            return finished, streak

    @staticmethod
    def today_daily_target() -> tuple[date, str]:
        today = _moscow_day()
        return today, _daily_key(today)

    def find_open(self, owner_key: str) -> OpenPuzzle | None:
        return self.find_for_turn(owner_key)[0]

    def find_for_turn(self, owner_key: str) -> tuple[OpenPuzzle | None, bool]:
        """Signal expiration so a late puzzle move cannot land on the player's game."""
        with session_scope(self._session_factory) as session:
            repository = PuzzleRepository(session)
            attempt = repository.find_active_attempt(owner_key)
            opened = _open_attempt(attempt) if attempt else None
            if opened is None or not opened.expired():
                return opened, False
            if repository.is_current(owner_key, opened.attempt):
                self._close(repository, opened.attempt, showed_solution=False, counted=False)
            return None, True

    def replayed_response(self, owner_key: str, context: RequestContext) -> PuzzleReply | None:
        """Return an exact stored puzzle answer before routing can reinterpret it."""
        with session_scope(self._session_factory) as session:
            replay = GameRepository(session).get_request_replay(
                context.skill_id,
                context.session_id,
                context.message_id,
                context.fingerprint,
                owner_key,
            )
            return _stored_reply(replay) if replay is not None else None

    def answer(
        self,
        owner_key: str,
        request: PuzzleRequest,
        context: RequestContext,
        open_puzzle: OpenPuzzle | None,
    ) -> PuzzleReply:
        """Store changing ranking answers for exact replay alongside puzzle actions."""
        if request.question is PuzzleQuestion.DAILY_EXPIRED:
            return PuzzleReply(_EXPIRED, active=open_puzzle is not None)
        if request.question is PuzzleQuestion.DAILY_UNAVAILABLE:
            return PuzzleReply(
                Speech.of("Задача дня — мат в один ход. Новая появится в полночь по Москве."),
                active=open_puzzle is not None,
            )
        if request.question in {PuzzleQuestion.HINT, PuzzleQuestion.REPEAT}:
            if open_puzzle is not None and open_puzzle.expired():
                return PuzzleReply(_EXPIRED, active=False)
            if open_puzzle is None:
                return PuzzleReply(Speech.of("Сейчас нет задачи. Скажите «решить задачу»."), active=False)
            if request.question is PuzzleQuestion.HINT:
                return self.hint(owner_key, open_puzzle, context)
            return self.present(open_puzzle, lead="Повторяю. ")
        return run_transaction_with_deadlock_retry(
            self._session_factory,
            lambda session: self._answer_in_transaction(session, owner_key, request, context, open_puzzle),
        )

    def _answer_in_transaction(
        self,
        session: Session,
        owner_key: str,
        request: PuzzleRequest,
        context: RequestContext,
        open_puzzle: OpenPuzzle | None,
    ) -> PuzzleReply:
        games = GameRepository(session)
        replay, created = self._claim(games, owner_key, context)
        if not created:
            return _stored_reply(replay) or self._replayed(owner_key, PuzzleRepository(session))
        puzzles = PuzzleRepository(session)
        if open_puzzle and open_puzzle.expired() and request.question is PuzzleQuestion.SOLUTION:
            return self._finalize(games, replay, PuzzleReply(_EXPIRED, active=False))
        if (
            open_puzzle is not None
            and request.question
            in {PuzzleQuestion.EXIT, PuzzleQuestion.SOLUTION, PuzzleQuestion.START, PuzzleQuestion.NEXT}
            and not puzzles.is_current(owner_key, open_puzzle.attempt)
        ):
            return self._finalize(games, replay, self._replayed(owner_key, puzzles))
        if request.question in {PuzzleQuestion.HISTORY, PuzzleQuestion.SOLVED_COUNT}:
            lead = "Списка решённых задач пока нет. " if request.question is PuzzleQuestion.HISTORY else ""
            reply = PuzzleReply(
                Speech.of(lead + solved_text(puzzles.solved_count(owner_key))), active=open_puzzle is not None
            )
        elif request.question in {PuzzleQuestion.STREAK, PuzzleQuestion.DAILY_STREAK, PuzzleQuestion.RANK}:
            reply = self._streak(puzzles, owner_key, open_puzzle is not None, request.question)
        elif request.question is PuzzleQuestion.EXIT:
            if open_puzzle is not None:
                self._close(puzzles, open_puzzle.attempt, showed_solution=False)
            reply = PuzzleReply(
                Speech.of("Выхожу из задач. Скажите «новая игра» или «продолжить»."),
                active=False,
            )
        elif request.question is PuzzleQuestion.SOLUTION:
            reply = (
                PuzzleReply(Speech.of("Сейчас нет задачи. Скажите «решить задачу»."), active=False)
                if open_puzzle is None
                else self._reveal(puzzles, open_puzzle)
            )
        else:
            reply = self._select(owner_key, puzzles, request, open_puzzle)
        return self._finalize(games, replay, reply)

    def play(self, owner_key: str, open_puzzle: OpenPuzzle, move_uci: str, context: RequestContext) -> PuzzleReply:
        """Judge one move against the recorded line; a wrong move is not played."""
        with session_scope(self._session_factory) as session:
            games = GameRepository(session)
            replay, created = self._claim(games, owner_key, context)
            if not created:
                return _stored_reply(replay) or self._replayed(owner_key, PuzzleRepository(session))
            puzzles = PuzzleRepository(session)
            if open_puzzle.expired():
                return self._finalize(games, replay, PuzzleReply(_EXPIRED, active=False))
            if not puzzles.is_current(owner_key, open_puzzle.attempt):
                return self._finalize(games, replay, self._replayed(owner_key, puzzles))
            puzzles.record_play(owner_key, open_puzzle.attempt.puzzle_id)
            board = open_puzzle.board()
            expected = chess.Move.from_uci(open_puzzle.expected)
            move = chess.Move.from_uci(move_uci)
            if move != expected and not _alternative_mate(board, expected, move):
                attempt = open_puzzle.attempt
                puzzles.advance(
                    attempt.owner_key,
                    attempt.puzzle_id,
                    attempt.revision,
                    node=attempt.node,
                    mistakes=attempt.mistakes + 1,
                    hints=attempt.hints,
                )
                reply = PuzzleReply(
                    Speech.of(
                        "Это не мат. Попробуйте ещё раз."
                        if ":" in attempt.puzzle_id
                        else f"Ход {_phrase(board, move)} задачу не решает. "
                        "Назовите другой ход или скажите «покажи решение»."
                    ),
                    active=True,
                )
            else:
                reply = self._accept(puzzles, open_puzzle, board, move)
            return self._finalize(games, replay, reply)

    def hint(self, owner_key: str, open_puzzle: OpenPuzzle, context: RequestContext) -> PuzzleReply:
        """Daily puzzles skip the theme hint because their goal is already known."""
        with session_scope(self._session_factory) as session:
            games = GameRepository(session)
            replay, created = self._claim(games, owner_key, context)
            if not created:
                return _stored_reply(replay) or self._replayed(owner_key, PuzzleRepository(session))
            puzzles = PuzzleRepository(session)
            attempt = open_puzzle.attempt
            if open_puzzle.expired():
                return self._finalize(games, replay, PuzzleReply(_EXPIRED, active=False))
            if not puzzles.is_current(owner_key, attempt):
                return self._finalize(games, replay, self._replayed(owner_key, puzzles))
            daily = ":" in attempt.puzzle_id
            stage = min(attempt.hints + 1, MAX_PUZZLE_HINT)
            puzzles.advance(
                attempt.owner_key,
                attempt.puzzle_id,
                attempt.revision,
                node=attempt.node,
                mistakes=attempt.mistakes,
                hints=stage,
            )
            board = open_puzzle.board()
            reply = PuzzleReply(
                Speech.of(_hint_text(board, chess.Move.from_uci(open_puzzle.expected), stage + int(daily))),
                active=True,
            )
            return self._finalize(games, replay, reply)

    def abandon(self, owner_key: str, open_puzzle: OpenPuzzle) -> None:
        """Leave the puzzle behind because the player asked for a game instead."""
        with session_scope(self._session_factory) as session:
            repository = PuzzleRepository(session)
            if repository.is_current(owner_key, open_puzzle.attempt):
                self._close(repository, open_puzzle.attempt, showed_solution=False)

    @staticmethod
    def resume_prompt(open_puzzle: OpenPuzzle) -> Speech:
        """Ask about the unfinished puzzle, not about an unfinished game."""
        board = open_puzzle.board()
        side = "белых" if board.turn == chess.WHITE else "черных"
        if open_puzzle.expired():
            return _EXPIRED
        if open_puzzle.is_replay:
            return Speech.of("Продолжить повтор задачи дня без зачёта?")
        return Speech.of(f"У вас есть нерешенная задача, ход {side}. Продолжить ее?")

    def daily_retry(self, owner_key: str) -> tuple[PendingPuzzleAction, Speech] | None:
        with session_scope(self._session_factory) as session:
            attempt = PuzzleRepository(session).find_attempt(owner_key, _daily_key(_moscow_day()))
        if attempt is None or attempt.status not in {PuzzleAttemptStatus.FAILED, PuzzleAttemptStatus.SOLVED}:
            return None
        prompt = (
            "Вы уже решили задачу дня. Повторить без зачёта?"
            if attempt.status is PuzzleAttemptStatus.SOLVED
            else "Вы уже слышали решение. Попробовать ещё раз без зачёта?"
        )
        return PendingPuzzleAction(PuzzleQuestion.DAILY, attempt.puzzle_id, attempt.revision), Speech.of(prompt)

    def help_warning(self, open_puzzle: OpenPuzzle, question: PuzzleQuestion) -> Speech:
        with session_scope(self._session_factory) as session:
            days = _previous_streak(PuzzleRepository(session), open_puzzle.attempt.owner_key, _moscow_day())
        hint = question is PuzzleQuestion.HINT
        prompt = "Подсказать?" if hint else "Показать решение?"
        if days:
            unit = plural_form(days, ("дня", "дней", "дней"))
            if hint:
                return Speech.of(f"Подсказка прервёт серию из {days} {unit}. {prompt}")
            return Speech.of(f"Если покажу ответ, серия из {days} {unit} прервётся. {prompt}")
        condition = "С подсказкой" if hint else "Если покажу ответ,"
        return Speech.of(f"{condition} день не засчитается. {prompt}")

    def present(self, open_puzzle: OpenPuzzle, lead: str = "") -> PuzzleReply:
        """Read the position out; the attempt itself is not touched."""
        board = open_puzzle.board()
        side = "белых" if board.turn == chess.WHITE else "черных"
        daily = ":" in open_puzzle.attempt.puzzle_id
        reading = read_board(board, complete=daily).speech.text
        if daily:
            if open_puzzle.expired():
                return PuzzleReply(_EXPIRED, active=False)
            if lead:
                intro = f"{lead}Ход {side}."
            elif open_puzzle.is_replay:
                intro = f"Мат в один ход. Ход {side}."
            else:
                rule = "Для серии решите без подсказок." if not open_puzzle.attempt.hints else "День не засчитается."
                intro = f"Задача дня — мат в один ход. {rule} Ход {side}."
            return PuzzleReply(
                Speech.of(f"{intro} {reading} Назовите ход."),
                active=True,
            )
        return PuzzleReply(
            Speech.of(f"{lead}Задача, ход {side}. {reading} Назовите лучший ход."),
            active=True,
        )

    def _select(
        self,
        owner_key: str,
        repository: PuzzleRepository,
        request: PuzzleRequest,
        open_puzzle: OpenPuzzle | None,
    ) -> PuzzleReply:
        """Pick the next puzzle by theme, or by the difficulty this owner is at."""
        if request.question is PuzzleQuestion.DAILY:
            day = _moscow_day()
            chosen = _daily_puzzle(day)
            key = _daily_key(day)
            if request.retry is not None:
                repository.load_profile(owner_key, for_update=True)
                original = repository.find_attempt(owner_key, key)
                if (
                    original is None
                    or request.retry.puzzle_id != key
                    or original.revision != request.retry.revision
                    or original.status not in {PuzzleAttemptStatus.FAILED, PuzzleAttemptStatus.SOLVED}
                ):
                    return PuzzleReply(
                        Speech.of("Задача изменилась. Скажите «задача дня»."), active=open_puzzle is not None
                    )
                if original.status is PuzzleAttemptStatus.SOLVED:
                    replay = repository.start_attempt(owner_key, _replay_key(day), replay=True)
                    return replace(self.present(OpenPuzzle(chosen, replay)), sound=SoundEvent.START)
            if open_puzzle is not None and open_puzzle.is_replay and not open_puzzle.expired():
                return self.present(open_puzzle)
            attempt = repository.start_attempt(owner_key, key, daily=True)
            if attempt.status is PuzzleAttemptStatus.SOLVED:
                result = (
                    f"Ваша серия — {_day_count(attempt.streak)}."
                    if attempt.streak
                    else "С подсказкой день не засчитан."
                )
                return PuzzleReply(
                    Speech.of(f"Вы уже решили задачу дня. {result} Новая будет завтра."),
                    active=open_puzzle is not None,
                )
            return replace(self.present(OpenPuzzle(chosen, attempt)), sound=SoundEvent.START)
        profile = repository.load_profile(owner_key, for_update=True)
        exclude = repository.last_practice_id(owner_key) if request.question is PuzzleQuestion.NEXT else None
        if open_puzzle is not None and ":" not in open_puzzle.attempt.puzzle_id:
            exclude = open_puzzle.puzzle.id
        pool = [entry for entry in catalogue() if entry.id != exclude]
        if request.theme is not None:
            pool = [entry for entry in pool if request.theme in entry.themes]
            if not pool:
                return PuzzleReply(
                    Speech.of("Задач на эту тему у меня нет. Скажите «решить задачу»."),
                    active=open_puzzle is not None,
                )
        if open_puzzle is not None:
            # Asking for another puzzle is a skip, not one of the documented
            # demotion triggers. A wrong attempt only counts when the player
            # asks for the solution or explicitly exits puzzle mode.
            self._close(repository, open_puzzle.attempt, showed_solution=False, counted=False)
        if request.theme is None:
            # The bucket narrows the choice; it never empties it.
            pool = [entry for entry in pool if entry.bucket is profile.bucket] or pool
        chosen = self._random.choice(pool)
        attempt = repository.start_attempt(owner_key, chosen.id)
        lead = "Тренировка. " if request.question is PuzzleQuestion.NEXT else ""
        return replace(self.present(OpenPuzzle(chosen, attempt), lead), sound=SoundEvent.START)

    def _accept(
        self,
        repository: PuzzleRepository,
        open_puzzle: OpenPuzzle,
        board: chess.Board,
        move: chess.Move,
    ) -> PuzzleReply:
        """Apply the found move and the forced reply that follows it."""
        puzzle = open_puzzle.puzzle
        index = _applied(open_puzzle.attempt.node)
        found = _phrase(board, move)
        if ":" in open_puzzle.attempt.puzzle_id:
            return self._solved(repository, open_puzzle, f"{found[0].upper()}{found[1:]}.")
        if index + 1 >= len(puzzle.moves):
            return self._solved(repository, open_puzzle, f"Верно: {found}. Задача решена.")
        after = board.copy(stack=False)
        # Only the recorded move can continue a line, and an accepted move that
        # is not it is a mate, which never continues one.
        after.push(move)
        answer = _phrase(after, chess.Move.from_uci(puzzle.moves[index + 1]))
        attempt = open_puzzle.attempt
        if index + 2 >= len(puzzle.moves):
            return self._solved(repository, open_puzzle, f"Верно: {found}. Я отвечаю {answer}, и задача решена.")
        repository.advance(
            attempt.owner_key,
            attempt.puzzle_id,
            attempt.revision,
            node=index + 2,
            mistakes=attempt.mistakes,
            hints=attempt.hints,
        )
        # The answer names both moves, so a check the forced reply parries is
        # still a check the player has just been told about.
        checked = after.is_check()
        after.push(chess.Move.from_uci(puzzle.moves[index + 1]))
        sound = SoundEvent.CHECK if checked or after.is_check() else SoundEvent.MOVE
        return PuzzleReply(Speech.of(f"Верно: {found}. Я отвечаю {answer}. Ваш ход."), active=True, sound=sound)

    def _solved(self, repository: PuzzleRepository, open_puzzle: OpenPuzzle, lead: str) -> PuzzleReply:
        clean = open_puzzle.attempt.mistakes == 0 and open_puzzle.attempt.hints == 0
        attempt = open_puzzle.attempt
        daily = ":" in attempt.puzzle_id
        invitation = _MORE
        days = None
        if daily:
            today = _moscow_day()
            if open_puzzle.expired():
                return PuzzleReply(_EXPIRED, active=False)
            if not open_puzzle.is_replay:
                days = _previous_streak(repository, attempt.owner_key, today) + 1 if not attempt.hints else 0
            invitation = ""
        self._finish(repository, attempt, PuzzleAttemptStatus.SOLVED, solved=True, clean=clean, daily_streak=days)
        series = ""
        if days is not None:
            series = " С подсказкой решение не входит в серию." if attempt.hints else _daily_praise(days)
        variant_speech: Speech | None = None
        daily_placement: str | None = None
        if not daily:
            variant_speech = Speech.of(f"{lead}{_PRACTICE_DAILY_NUDGE}")
            daily_placement = "practice_solved"
        elif days is not None and days > 0:
            variant_speech = Speech.of(f"{lead}{series}{_DAILY_TRAINING_BRIDGE}")
        return PuzzleReply(
            Speech.of(f"{lead}{series}{invitation}"),
            active=False,
            sound=SoundEvent.SUCCESS,
            variant_speech=variant_speech,
            daily_placement=daily_placement,
        )

    def _reveal(self, repository: PuzzleRepository, open_puzzle: OpenPuzzle) -> PuzzleReply:
        """Say the whole remaining line and close the attempt as a failure."""
        board = open_puzzle.board()
        phrases = []
        for uci in open_puzzle.puzzle.moves[_applied(open_puzzle.attempt.node) :]:
            move = chess.Move.from_uci(uci)
            phrases.append(_phrase(board, move))
            board.push(move)
        attempt = open_puzzle.attempt
        if ":" in attempt.puzzle_id:
            attempt = repository.advance(
                attempt.owner_key, attempt.puzzle_id, attempt.revision, attempt.node, attempt.mistakes, MAX_PUZZLE_HINT
            )
        self._finish(repository, attempt, PuzzleAttemptStatus.FAILED, solved=False, clean=False)
        more = "" if ":" in attempt.puzzle_id else _MORE
        return PuzzleReply(Speech.of(f"Решение: {', '.join(phrases)}.{more}"), active=False)

    @staticmethod
    def _streak(repository: PuzzleRepository, owner_key: str, active: bool, question: PuzzleQuestion) -> PuzzleReply:
        today = _moscow_day()
        today_id = _daily_key(today)
        days = _current_streak(repository, owner_key, today)
        ahead = repository.count_daily_ahead(owner_key, today_id, _daily_key(today - timedelta(days=1)), days)
        players = plural_form(ahead, ("игрок", "игрока", "игроков"))
        comparison = f"Впереди вас {ahead} {players}." if ahead else "Впереди никого."
        if question is PuzzleQuestion.RANK and days:
            comparison = f"Вы на {ahead + 1}-м месте."
        return PuzzleReply(Speech.of(f"{streak_text(days)} {comparison}"), active=active)

    def _replayed(self, owner_key: str, repository: PuzzleRepository) -> PuzzleReply:
        """A re-delivered request changes nothing and says where the attempt stands."""
        attempt = repository.find_active_attempt(owner_key)
        open_puzzle = _open_attempt(attempt) if attempt is not None else None
        if open_puzzle is None:
            return PuzzleReply(Speech.of(f"Эта задача уже закончена.{_MORE}"), active=False)
        return self.present(open_puzzle)

    def _close(
        self,
        repository: PuzzleRepository,
        attempt: PuzzleAttempt,
        showed_solution: bool,
        counted: bool | None = None,
    ) -> None:
        """Only practice penalizes leaving after a wrong move."""
        failed = showed_solution or (attempt.mistakes > 0 and ":" not in attempt.puzzle_id)
        counts = failed if counted is None else counted
        status = PuzzleAttemptStatus.FAILED if counts else PuzzleAttemptStatus.ABANDONED
        self._finish(repository, attempt, status, solved=False, clean=False, counted=counts)

    def _finish(
        self,
        repository: PuzzleRepository,
        attempt: PuzzleAttempt,
        status: PuzzleAttemptStatus,
        solved: bool,
        clean: bool,
        counted: bool = True,
        daily_streak: int | None = None,
    ) -> None:
        """Close the attempt and store the difficulty it leaves, in one flush."""
        profile = repository.load_profile(attempt.owner_key, for_update=True)
        if counted and ":" not in attempt.puzzle_id:
            profile = _next_profile(profile, solved=solved, clean=clean)
        repository.finish_attempt(
            attempt.owner_key,
            attempt.puzzle_id,
            attempt.revision,
            status,
            profile,
            daily_streak=(daily_streak or 0) if ":" in attempt.puzzle_id else None,
        )

    @staticmethod
    def _claim(
        repository: GameRepository,
        owner_key: str,
        context: RequestContext,
    ) -> tuple[RequestReplayRow, bool]:
        """Claim the replay key; `False` means this request was already applied.

        The claim carries no game id: a puzzle is not a turn, and nothing may
        later resume it as one.
        """
        return repository.record_request(
            context.skill_id,
            context.session_id,
            context.message_id,
            context.fingerprint,
            owner_key,
            traffic_source=context.traffic_source,
        )

    @staticmethod
    def _finalize(
        repository: GameRepository,
        replay: RequestReplayRow,
        reply: PuzzleReply,
    ) -> PuzzleReply:
        repository.store_response(replay, _reply_payload(reply))
        return reply


def _reply_payload(reply: PuzzleReply) -> str:
    payload: dict[str, object] = {
        "kind": "puzzle_reply",
        "text": reply.speech.text,
        "tts": reply.speech.tts,
        "active": reply.active,
        "sound": reply.sound.value if reply.sound is not None else None,
    }
    if reply.variant_speech is not None:
        payload["variant_text"] = reply.variant_speech.text
        payload["variant_tts"] = reply.variant_speech.tts
    if reply.daily_placement is not None:
        payload["daily_placement"] = reply.daily_placement
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _stored_reply(replay: RequestReplayRow) -> PuzzleReply | None:
    if replay.response_payload is None:
        return None
    try:
        payload = json.loads(replay.response_payload)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("kind") != "puzzle_reply":
        return None
    text = payload.get("text")
    tts = payload.get("tts")
    active = payload.get("active")
    sound_raw = payload.get("sound")
    if not isinstance(text, str) or (tts is not None and not isinstance(tts, str)) or not isinstance(active, bool):
        return None
    try:
        sound = SoundEvent(sound_raw) if isinstance(sound_raw, str) else None
    except ValueError:
        sound = None
    variant_text = payload.get("variant_text")
    variant_tts = payload.get("variant_tts")
    variant_speech = (
        Speech(variant_text, variant_tts if isinstance(variant_tts, str) else None)
        if isinstance(variant_text, str)
        else None
    )
    placement_raw = payload.get("daily_placement")
    daily_placement = placement_raw if isinstance(placement_raw, str) else None
    return PuzzleReply(Speech(text, tts), active, sound, variant_speech, daily_placement)


def _open_attempt(attempt: PuzzleAttempt) -> OpenPuzzle | None:
    puzzle = _find_puzzle(attempt.puzzle_id)
    return OpenPuzzle(puzzle, attempt) if puzzle is not None else None


def _next_profile(profile: PuzzleProfile, solved: bool, clean: bool) -> PuzzleProfile:
    """Where a finished attempt leaves the difficulty and the two streaks.

    The streaks keep counting past the step they trigger, so the series the
    player is told is the series they are actually on.
    """
    if solved and clean:
        streak = profile.clean_streak + 1
        bucket = profile.bucket.harder() if streak % CLEAN_SOLVES_TO_PROMOTE == 0 else profile.bucket
        return replace(profile, bucket=bucket, clean_streak=streak, failure_streak=0)
    if solved:
        # Solved with a hint or after a mistake: not a clean run, but it does
        # break the run of failures that demotes the difficulty.
        return replace(profile, clean_streak=0, failure_streak=0)
    failures = profile.failure_streak + 1
    bucket = profile.bucket.easier() if failures % FAILURES_TO_DEMOTE == 0 else profile.bucket
    return replace(profile, bucket=bucket, clean_streak=0, failure_streak=failures)


def _find_puzzle(puzzle_id: str) -> Puzzle | None:
    catalogue_id = puzzle_id.rpartition(":")[2]
    for entry in daily_catalogue() if ":" in puzzle_id else catalogue():
        if entry.id == catalogue_id:
            return entry
    return None


def _applied(node: int) -> int:
    """How many moves of the line are on the board.

    A fresh attempt stores nothing, but the move that creates the position is
    always applied: it is the opponent's, not something the player has to find.
    """
    return node or 1


def _alternative_mate(board: chess.Board, expected: chess.Move, move: chess.Move) -> bool:
    """A different mate solves a mate just as well; nothing else is an alternative."""
    return _mates(board, expected) and _mates(board, move)


def _mates(board: chess.Board, move: chess.Move) -> bool:
    after = board.copy(stack=False)
    after.push(move)
    return after.is_checkmate()


def _phrase(board: chess.Board, move: chess.Move) -> str:
    """Name a move as a phrase, without the full stop that ends a sentence."""
    return describe_move(board, move).text.rstrip(".")


def _hint_text(board: chess.Board, move: chess.Move, stage: int) -> str:
    again = " Скажите «подскажи» еще раз."
    if stage <= 1:
        return f"Подсказка: {_idea(board, move)}.{again}"
    if stage == 2:
        piece = board.piece_at(move.from_square)
        name = PIECE_NAMES[piece.piece_type] if piece is not None else "фигура"
        return f"Подсказка: ходит {name}.{again}"
    if stage == 3:
        return f"Подсказка: поле назначения — {chess.square_name(move.to_square)}.{again}"
    return f"Полная подсказка: {_phrase(board, move)}."


def _idea(board: chess.Board, move: chess.Move) -> str:
    """The first hint: what kind of move solves it, not which one."""
    after = board.copy(stack=False)
    after.push(move)
    if after.is_checkmate():
        return "решение — мат"
    if after.is_check():
        return "решение начинается с шаха"
    if board.is_capture(move):
        return "решение начинается со взятия"
    if move.promotion is not None:
        return "решает превращение пешки"
    return "решает тихий ход, а не взятие"
