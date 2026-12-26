"""Permanent aggregate analytics without direct Alice identifiers."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from yura_chess.application.command_router import CommandKind
from yura_chess.domain.game import GameStatus, PlayerColor
from yura_chess.domain.puzzle import PuzzleAttemptStatus
from yura_chess.storage.game_repository import GameRepository
from yura_chess.storage.models import (
    GameMoveRow,
    GameRow,
    PuzzleAttemptRow,
    PuzzleProfileRow,
    UsageRequestRow,
    UsageUserRow,
)
from yura_chess.storage.puzzle_repository import PuzzleRepository
from yura_chess.storage.usage_repository import DailyUsage, UsageRepository, request_key

REAL_OWNER = "a" * 64
TEST_OWNER = "b" * 64


def record_action(repository: UsageRepository, owner: str, session_id: str, message_id: str, when: datetime) -> None:
    repository.record_request(
        owner,
        "skill",
        session_id,
        message_id,
        "real",
        when,
        command_kind="help",
        routing_outcome="handled",
    )


def test_usage_schema_cannot_store_raw_identifiers_or_conversation_data() -> None:
    user_columns = {column.name for column in inspect(UsageUserRow).columns}
    request_columns = {column.name for column in inspect(UsageRequestRow).columns}

    assert user_columns == {
        "owner_key",
        "traffic_source",
        "first_seen_at",
        "last_seen_at",
        "review_prompted_at",
        "review_prompt_count",
        "review_prompts_disabled",
        "daily_nudge_day",
        "daily_nudge_ignored_streak",
    }
    assert request_columns == {
        "request_key",
        "owner_key",
        "session_key",
        "release_id",
        "command_kind",
        "resolution_status",
        "routing_outcome",
        "review_prompt_kind",
        "daily_prompt_kind",
        "player_move_at",
        "created_at",
    }


def test_recording_is_idempotent_and_test_classification_never_downgrades(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 7, 23, 12, 0, 0)

    repository.record_request(REAL_OWNER, "skill", "raw-session", "1", "real", now)
    repository.record_request(REAL_OWNER, "skill", "raw-session", "1", "real", now)
    repository.record_request(REAL_OWNER, "skill", "test-session", "2", "test", now + timedelta(minutes=1))
    repository.record_request(REAL_OWNER, "skill", "later-session", "3", "real", now + timedelta(minutes=2))
    session.commit()

    user = session.get(UsageUserRow, REAL_OWNER)
    requests = session.scalars(select(UsageRequestRow).order_by(UsageRequestRow.created_at)).all()
    assert user is not None
    assert user.traffic_source == "test"
    assert user.first_seen_at == now
    assert user.last_seen_at == now + timedelta(minutes=2)
    assert len(requests) == 3
    assert all(row.session_key not in {"raw-session", "test-session", "later-session"} for row in requests)


def test_request_quality_fields_upgrade_an_existing_idempotent_event(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 7, 24, 12, 0, 0)
    repository.record_request(REAL_OWNER, "skill", "session", "1", "real", now)
    repository.record_request(
        REAL_OWNER,
        "skill",
        "session",
        "1",
        "real",
        now + timedelta(seconds=1),
        release_id="ghcr.io/example/yura-chess:abc123",
        command_kind="move",
        resolution_status="resolved",
        routing_outcome="handled",
    )
    session.commit()

    row = session.scalars(select(UsageRequestRow)).one()
    assert row.created_at == now
    assert row.release_id == "ghcr.io/example/yura-chess:abc123"
    assert (row.command_kind, row.resolution_status, row.routing_outcome) == ("move", "resolved", "handled")


def test_review_prompt_is_claimed_once_after_an_engaged_game_finishes(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 8, 30, 12, 0, 0)
    repository.record_request(REAL_OWNER, "skill", "session", "1", "real", now)
    game = GameRepository(session).create_game(REAL_OWNER, PlayerColor.WHITE)
    GameRepository(session).append_moves(
        game.id,
        REAL_OWNER,
        game.revision,
        ("e2e4", "e7e5"),
        GameStatus.FINISHED,
    )

    assert repository.claim_review_prompt(REAL_OWNER, now) is True
    assert repository.claim_review_prompt(REAL_OWNER, now + timedelta(minutes=1)) is False
    assert session.get(UsageUserRow, REAL_OWNER).review_prompted_at == now


def test_review_prompt_requires_real_traffic_and_a_value_milestone(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 8, 30, 12, 0, 0)
    repository.record_request(REAL_OWNER, "skill", "session", "1", "real", now)
    for index in range(3):
        repository.record_request(TEST_OWNER, "skill", f"session-{index}", "1", "test", now)
    game = GameRepository(session).create_game(TEST_OWNER, PlayerColor.WHITE)
    GameRepository(session).append_moves(game.id, TEST_OWNER, game.revision, ("e2e4", "e7e5"))

    assert repository.claim_review_prompt(REAL_OWNER, now) is False
    assert repository.claim_review_prompt(TEST_OWNER, now) is False


def test_three_clean_puzzles_unlock_the_review_prompt(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 8, 30, 12, 0, 0)
    repository.record_request(REAL_OWNER, "skill", "session", "1", "real", now)
    session.add(PuzzleProfileRow(owner_key=REAL_OWNER, clean_streak=3))
    session.flush()

    assert repository.claim_review_prompt(REAL_OWNER, now) is True


def test_review_prompts_have_one_reminder_after_thirty_days_and_permanent_opt_out(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 8, 30, 12)
    repository.record_request(REAL_OWNER, "skill", "session", "1", "real", now)
    session.add(PuzzleProfileRow(owner_key=REAL_OWNER, clean_streak=3))
    session.flush()

    assert repository.claim_review_prompt(REAL_OWNER, now)
    assert not repository.claim_review_prompt(REAL_OWNER, now + timedelta(days=30, microseconds=-1))
    assert repository.claim_review_prompt(REAL_OWNER, now + timedelta(days=30))
    assert not repository.claim_review_prompt(REAL_OWNER, now + timedelta(days=60))
    repository.disable_review_prompts(REAL_OWNER)
    user = session.get(UsageUserRow, REAL_OWNER)
    assert user.review_prompt_count == 2
    assert user.review_prompts_disabled


def test_opt_out_blocks_eligible_prompts_without_affecting_another_user(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 8, 30, 12)
    for owner in (REAL_OWNER, TEST_OWNER):
        repository.record_request(owner, "skill", owner, "1", "real", now)
        session.add(PuzzleProfileRow(owner_key=owner, clean_streak=3))
    session.flush()
    repository.disable_review_prompts(REAL_OWNER)

    assert not repository.claim_review_prompt(REAL_OWNER, now)
    assert repository.claim_review_prompt(TEST_OWNER, now)


def test_replaced_games_and_repeat_visits_do_not_unlock_review_prompts(session: Session) -> None:
    repository = UsageRepository(session)
    now = datetime(2026, 8, 30, 12)
    for index in range(3):
        repository.record_request(REAL_OWNER, "skill", f"visit-{index}", "1", "real", now)
    games = GameRepository(session)
    game = games.create_game(REAL_OWNER, PlayerColor.WHITE)
    games.append_moves(game.id, REAL_OWNER, game.revision, ("e2e4", "e7e5"), GameStatus.RESIGNED)

    assert not repository.claim_review_prompt(REAL_OWNER, now)


def test_dashboard_separates_real_test_and_all_traffic(session: Session) -> None:
    now = datetime(2026, 7, 23, 12, 0, 0)
    usage = UsageRepository(session)
    usage.record_request(REAL_OWNER, "skill", "real-session", "1", "real", now)
    record_action(usage, REAL_OWNER, "real-session", "2", now + timedelta(minutes=1))
    usage.record_request(TEST_OWNER, "skill", "test-session", "1", "test", now)
    games = GameRepository(session)
    real_game = games.create_game(REAL_OWNER, PlayerColor.WHITE)
    games.append_moves(real_game.id, REAL_OWNER, real_game.revision, ("e2e4", "e7e5"), GameStatus.FINISHED)
    games.create_game(TEST_OWNER, PlayerColor.WHITE)
    session.commit()

    real = usage.dashboard("real", now + timedelta(hours=1), period="all").totals
    test = usage.dashboard("test", now + timedelta(hours=1), period="all").totals
    all_traffic = usage.dashboard("all", now + timedelta(hours=1), period="all").totals

    assert (real.launches, real.actions, real.users, real.sessions) == (1, 1, 1, 1)
    assert (real.engaged_games, real.player_moves, real.finished_games) == (1, 1, 1)
    assert (test.launches, test.actions, test.users, test.sessions) == (1, 0, 0, 0)
    assert (all_traffic.launches, all_traffic.actions, all_traffic.users, all_traffic.sessions) == (2, 1, 1, 1)


def test_launches_do_not_make_an_accidental_visitor_active(session: Session) -> None:
    now = datetime(2026, 7, 23, 12)
    usage = UsageRepository(session)
    usage.record_request(REAL_OWNER, "skill", "accidental", "0", "real", now)
    usage.record_request(
        REAL_OWNER,
        "skill",
        "accidental",
        "1",
        "real",
        now + timedelta(minutes=1),
        command_kind="exit",
        routing_outcome="handled",
    )
    usage.record_request(
        TEST_OWNER,
        "skill",
        "intentional",
        "0",
        "real",
        now,
        command_kind="move",
        resolution_status="ambiguous",
        routing_outcome="handled",
    )
    usage.record_request(
        TEST_OWNER,
        "skill",
        "intentional",
        "1",
        "real",
        now + timedelta(minutes=2),
        command_kind="illegal_move",
        routing_outcome="illegal_move",
    )
    session.commit()

    snapshot = usage.dashboard("real", now + timedelta(hours=1))

    assert (snapshot.totals.launches, snapshot.totals.actions, snapshot.totals.users, snapshot.totals.sessions) == (
        2,
        1,
        1,
        1,
    )
    assert snapshot.daily[-1].new_users == 1


def test_launch_is_grouped_on_the_first_request_even_when_action_is_later(session: Session) -> None:
    usage = UsageRepository(session)
    first = datetime(2026, 6, 1, 12)
    usage.record_request(REAL_OWNER, "skill", "one-session", "0", "real", first)
    record_action(usage, REAL_OWNER, "one-session", "1", datetime(2026, 7, 1, 12))
    session.commit()

    july = usage.dashboard("real", datetime(2026, 7, 2, 12), period="month")

    assert (july.totals.launches, july.totals.actions, july.totals.users, july.totals.sessions) == (0, 1, 1, 1)


def test_replaced_games_are_counted_as_completed_games(session: Session) -> None:
    now = datetime(2026, 7, 23, 12)
    usage = UsageRepository(session)
    record_action(usage, REAL_OWNER, "session", "1", now)
    games = GameRepository(session)
    games.create_game(REAL_OWNER, PlayerColor.WHITE)
    games.resign_active_games(REAL_OWNER)
    completed = games.create_game(REAL_OWNER, PlayerColor.WHITE)
    games.append_moves(completed.id, REAL_OWNER, completed.revision, ("e2e4", "e7e5"), GameStatus.FINISHED)
    for row in session.scalars(select(GameRow)):
        row.updated_at = now
    session.commit()

    assert usage.dashboard("real", now + timedelta(hours=1), period="all").totals.finished_games == 2
    assert usage.dashboard("real", now + timedelta(hours=1), period="month").totals.finished_games == 2


def test_dashboard_chart_supports_month_year_and_all_time_periods(session: Session) -> None:
    now = datetime(2026, 7, 23, 12, 0, 0)
    usage = UsageRepository(session)
    record_action(usage, REAL_OWNER, "old-session", "1", datetime(2025, 5, 2, 12, 0, 0))
    record_action(usage, REAL_OWNER, "current-session", "1", now)
    session.commit()

    month_snapshot = usage.dashboard("real", now, period="month")
    year_snapshot = usage.dashboard("real", now, period="year")
    all_time_snapshot = usage.dashboard("real", now, period="all")
    month = month_snapshot.daily
    year = year_snapshot.daily
    all_time = all_time_snapshot.daily

    assert len(month) == 30
    assert (month[0].day, month[-1].day, sum(point.actions for point in month)) == (
        date(2026, 6, 24),
        date(2026, 7, 23),
        1,
    )
    assert len(year) == 12
    assert (year[0].day, year[-1].day, sum(point.actions for point in year)) == (
        date(2025, 8, 1),
        date(2026, 7, 1),
        1,
    )
    assert (all_time[0].day, all_time[-1].day, sum(point.actions for point in all_time)) == (
        date(2025, 5, 1),
        date(2026, 7, 1),
        2,
    )
    assert month_snapshot.totals.actions == year_snapshot.totals.actions == 1
    assert all_time_snapshot.totals.actions == 2


def test_chart_series_carry_every_selectable_metric(session: Session) -> None:
    played = datetime(2026, 7, 22, 12, 0, 0)
    usage = UsageRepository(session)
    usage.record_request(REAL_OWNER, "skill", "session", "1", "real", played)
    record_action(usage, REAL_OWNER, "session", "2", played + timedelta(minutes=1))
    games = GameRepository(session)
    game = games.create_game(REAL_OWNER, PlayerColor.WHITE)
    games.append_moves(game.id, REAL_OWNER, game.revision, ("e2e4", "e7e5"))
    session.add(PuzzleAttemptRow(owner_key=REAL_OWNER, puzzle_id="opened", revision=1, created_at=played))
    session.flush()
    rows = {row.id: row for row in session.scalars(select(GameRow))}
    rows[game.id].created_at = played
    for move in session.scalars(select(GameMoveRow)):
        move.created_at = played
    session.commit()

    month = {point.day: point for point in usage.dashboard("real", played, period="month").daily}
    all_time = {point.day: point for point in usage.dashboard("real", played, period="all").daily}
    day = month[date(2026, 7, 22)]
    bucket = all_time[date(2026, 7, 1)]

    assert (day.launches, day.actions, day.users, day.sessions, day.new_users) == (1, 1, 1, 1, 1)
    assert (day.player_moves, day.engaged_games, day.puzzle_plays) == (1, 1, 1)
    assert (bucket.launches, bucket.actions, bucket.users, bucket.sessions) == (1, 1, 1, 1)
    assert (bucket.player_moves, bucket.engaged_games, bucket.puzzle_plays) == (1, 1, 1)
    assert month[date(2026, 7, 21)] == DailyUsage(date(2026, 7, 21))


def test_opened_puzzle_counts_without_a_move_and_reopening_does_not_add_one(session: Session) -> None:
    opened = datetime(2026, 7, 22, 12)
    usage = UsageRepository(session)
    usage.record_request(REAL_OWNER, "skill", "session", "1", "real", opened)
    puzzles = PuzzleRepository(session)
    puzzles.start_attempt(REAL_OWNER, "opened")
    puzzles.start_attempt(REAL_OWNER, "opened")
    attempt = session.get(PuzzleAttemptRow, (REAL_OWNER, "opened"))
    assert attempt is not None
    attempt.created_at = opened
    session.commit()

    month = usage.dashboard("real", opened, period="month")
    all_time = usage.dashboard("real", opened, period="all")

    assert month.totals.puzzle_plays == all_time.totals.puzzle_plays == 1
    assert sum(day.puzzle_plays for day in month.daily) == 1


def test_activity_in_more_than_one_session_does_not_count_without_accepted_moves(session: Session) -> None:
    newcomer = "c" * 64
    first = datetime(2026, 7, 21, 12, 0, 0)
    second = datetime(2026, 7, 22, 12, 0, 0)
    usage = UsageRepository(session)
    record_action(usage, REAL_OWNER, "first-visit", "1", first)
    record_action(usage, REAL_OWNER, "second-visit", "2", second)
    usage.record_request(newcomer, "skill", "only-visit", "1", "real", second)
    record_action(usage, newcomer, "only-visit", "2", second + timedelta(minutes=1))
    session.commit()

    snapshot = usage.dashboard("real", second, period="month")
    days = {point.day: point for point in snapshot.daily}
    all_time = usage.dashboard("real", second, period="all")
    july = all_time.daily[-1]

    assert (days[date(2026, 7, 21)].users, days[date(2026, 7, 21)].new_users) == (1, 1)
    assert days[date(2026, 7, 21)].returning_users == 0
    assert (days[date(2026, 7, 22)].users, days[date(2026, 7, 22)].new_users) == (2, 1)
    assert days[date(2026, 7, 22)].returning_users == 0
    assert (july.day, july.users, july.new_users, july.returning_users) == (date(2026, 7, 1), 2, 2, 0)
    assert sum(point.new_users for point in all_time.daily) == all_time.totals.users


def test_returned_players_are_counted_once_per_bucket_when_they_play_again(session: Session) -> None:
    usage = UsageRepository(session)
    legacy_player = "c" * 64
    same_day_player = "d" * 64
    past_return = "e" * 64
    old = datetime(2025, 6, 1, 8)
    yesterday = datetime(2026, 7, 23, 20)
    today = datetime(2026, 7, 23, 21)
    now = today + timedelta(hours=2)

    def accepted(owner: str, delivery: str, message: str, when: datetime) -> None:
        source = "test" if owner == TEST_OWNER else "real"
        usage.record_request(owner, "skill", delivery, message, source, when)
        move = session.get(UsageRequestRow, request_key("skill", delivery, message))
        assert move is not None
        move.player_move_at = when

    accepted(REAL_OWNER, "first", "1", old)
    accepted(REAL_OWNER, "first", "2", old + timedelta(days=1))
    accepted(same_day_player, "same-day-first", "1", yesterday)
    accepted(same_day_player, "same-day-second", "1", yesterday + timedelta(minutes=1))
    accepted(past_return, "past-first", "1", old)
    accepted(past_return, "past-second", "1", old + timedelta(days=1))
    accepted(past_return, "past-third", "1", yesterday)
    accepted(TEST_OWNER, "test-first", "1", old)
    accepted(TEST_OWNER, "test-second", "1", old + timedelta(days=1))

    record_action(usage, legacy_player, "legacy-launch", "1", old)
    games = GameRepository(session)
    for owner in (legacy_player, REAL_OWNER):
        game = games.create_game(owner, PlayerColor.WHITE)
        games.append_moves(game.id, owner, game.revision, ("e2e4",))
        session.scalars(select(GameMoveRow).where(GameMoveRow.game_id == game.id)).one().created_at = old
    session.commit()

    assert usage.cached_dashboard("real", now, period="all").daily[-1].returning_users == 2
    session.commit()

    accepted(REAL_OWNER, "second", "1", today)
    accepted(REAL_OWNER, "second", "2", today + timedelta(minutes=1))
    accepted(REAL_OWNER, "third", "1", today + timedelta(minutes=2))
    accepted(past_return, "past-fourth", "1", today + timedelta(minutes=3))
    accepted(same_day_player, "same-day-second", "2", today + timedelta(minutes=4))
    session.commit()

    month = usage.cached_dashboard("real", now, period="month")
    all_time = usage.cached_dashboard("real", now, period="all")
    assert month == usage.dashboard("real", now, period="month")
    assert all_time == usage.dashboard("real", now, period="all")
    assert [point.returning_users for point in month.daily[-3:]] == [0, 2, 2]
    assert all_time.daily[0].returning_users == 1
    assert all_time.daily[-1].returning_users == 3
    quiet_day = usage.cached_dashboard("real", now + timedelta(days=1), period="month").daily[-1]
    assert quiet_day.returning_users == 0


def test_dashboard_groups_utc_timestamps_by_moscow_day_and_month(session: Session) -> None:
    usage = UsageRepository(session)
    record_action(usage, REAL_OWNER, "june", "1", datetime(2026, 6, 30, 20, 59, 59))
    record_action(usage, REAL_OWNER, "july", "1", datetime(2026, 6, 30, 21, 0, 0))
    record_action(usage, REAL_OWNER, "before-midnight", "1", datetime(2026, 7, 23, 20, 59, 59))
    record_action(usage, REAL_OWNER, "after-midnight", "1", datetime(2026, 7, 23, 21, 0, 0))
    session.commit()

    month = usage.dashboard("real", datetime(2026, 7, 23, 21, 30, 0), period="month").daily
    all_time = usage.dashboard("real", datetime(2026, 7, 23, 21, 30, 0), period="all").daily

    daily_actions = {point.day: point.actions for point in month}
    monthly_actions = {point.day: point.actions for point in all_time}
    assert month[-1].day == date(2026, 7, 24)
    assert (daily_actions[date(2026, 7, 23)], daily_actions[date(2026, 7, 24)]) == (1, 1)
    assert (monthly_actions[date(2026, 6, 1)], monthly_actions[date(2026, 7, 1)]) == (1, 3)


def test_every_recordable_command_kind_fits_the_column() -> None:
    """A longer command value would fail the insert, not shorten the usage row."""
    limit = UsageRequestRow.__table__.columns["command_kind"].type.length
    recordable = [kind.value for kind in CommandKind]

    assert [value for value in recordable if len(value) > limit] == []


def test_daily_nudge_enforces_daily_cap_pause_and_reset(session: Session) -> None:
    usage = UsageRepository(session)
    puzzles = PuzzleRepository(session)

    def req(day: date, seq: int) -> str:
        usage.record_request(
            REAL_OWNER, "skill", f"s-{day.isoformat()}", str(seq), "real", datetime(day.year, day.month, day.day, 12, 0)
        )
        return request_key("skill", f"s-{day.isoformat()}", str(seq))

    d1 = date(2026, 12, 25)
    # Day 1: first nudge succeeds, second on the same day is blocked.
    r1 = req(d1, 1)
    r2 = req(d1, 2)
    assert usage.claim_daily_nudge(REAL_OWNER, d1, "20261225:abc", r1, "game_over") is True
    assert usage.claim_daily_nudge(REAL_OWNER, d1, "20261225:abc", r2, "practice_solved") is False
    assert session.get(UsageRequestRow, r1).daily_prompt_kind == "game_over"
    assert session.get(UsageRequestRow, r2).daily_prompt_kind is None

    # Day 2 (D1 ignored): second nudge allowed, records 1 prior ignored day.
    d2 = d1 + timedelta(days=1)
    assert usage.claim_daily_nudge(REAL_OWNER, d2, "20261226:def", req(d2, 1), "returning_idle") is True
    user = session.get(UsageUserRow, REAL_OWNER)
    assert user.daily_nudge_day == d2
    assert user.daily_nudge_ignored_streak == 1

    # Days D2+1..D2+3 (D2 also ignored): paused without mutating DB state.
    for offset in (1, 2, 3):
        paused_day = d2 + timedelta(days=offset)
        assert (
            usage.claim_daily_nudge(REAL_OWNER, paused_day, f"{paused_day:%Y%m%d}:x", req(paused_day, 1), "game_over")
            is False
        )
        assert session.get(UsageUserRow, REAL_OWNER).daily_nudge_day == d2
        assert session.get(UsageUserRow, REAL_OWNER).daily_nudge_ignored_streak == 1

    # Day D2+4: resumes and resets ignored streak.
    d6 = d2 + timedelta(days=4)
    assert usage.claim_daily_nudge(REAL_OWNER, d6, "20261230:ghi", req(d6, 1), "practice_solved") is True
    assert session.get(UsageUserRow, REAL_OWNER).daily_nudge_day == d6
    assert session.get(UsageUserRow, REAL_OWNER).daily_nudge_ignored_streak == 0

    # Opening today's daily without finishing does not block; solving or failing it does.
    d7 = d6 + timedelta(days=1)
    puzzles.start_attempt(REAL_OWNER, "20261230:ghi", daily=True)
    today_attempt = puzzles.start_attempt(REAL_OWNER, "20261231:jkl", daily=True)
    puzzles.finish_attempt(
        REAL_OWNER,
        "20261231:jkl",
        today_attempt.revision,
        status=PuzzleAttemptStatus.SOLVED,
        profile=puzzles.load_profile(REAL_OWNER, for_update=True),
        daily_streak=1,
    )
    assert usage.claim_daily_nudge(REAL_OWNER, d7, "20261231:jkl", req(d7, 1), "game_over") is False

    # Late return (D6+10): never triggers a fresh pause, and prior open kept streak at 0.
    d16 = d6 + timedelta(days=10)
    assert usage.claim_daily_nudge(REAL_OWNER, d16, "20270109:mno", req(d16, 1), "returning_untouched") is True
    assert session.get(UsageUserRow, REAL_OWNER).daily_nudge_ignored_streak == 0


def test_bounded_bucket_queries_match_uncached_dashboard_across_month_boundaries(session: Session) -> None:
    usage = UsageRepository(session)
    owner_old = "1" * 64
    owner_new = "2" * 64
    owner_empty_then_active = "3" * 64

    # Prior month activity (November MSK) + session spanning midnight into December MSK.
    record_action(usage, owner_old, "s-nov", "1", datetime(2026, 11, 20, 10, 0))
    usage.record_request(owner_old, "skill", "s-cross", "1", "real", datetime(2026, 11, 30, 20, 55))
    record_action(usage, owner_old, "s-cross", "2", datetime(2026, 11, 30, 21, 5))  # 00:05 Dec 1 MSK
    # Launch-only in Nov, first real action in Dec -> still a new_user in Dec!
    usage.record_request(owner_empty_then_active, "skill", "s-emp", "1", "real", datetime(2026, 11, 25, 10, 0))
    record_action(usage, owner_empty_then_active, "s-dec-act", "1", datetime(2026, 12, 5, 10, 0))
    # Brand-new user in Dec (closed day + today), plus a session and game spanning midnight Dec 25 -> Dec 26 MSK.
    record_action(usage, owner_new, "s-new-1", "1", datetime(2026, 12, 10, 10, 0))
    record_action(usage, owner_new, "s-span-day", "1", datetime(2026, 12, 25, 20, 55))
    record_action(usage, owner_new, "s-span-day", "2", datetime(2026, 12, 25, 21, 5))  # 00:05 Dec 26 MSK
    record_action(usage, owner_new, "s-new-2", "1", datetime(2026, 12, 26, 9, 0))
    game = GameRepository(session).create_game(owner_new, PlayerColor.WHITE)
    session.add(
        GameMoveRow(game_id=game.id, ply=0, uci="e2e4", actor="player", created_at=datetime(2026, 12, 25, 10, 0))
    )
    session.add(
        GameMoveRow(game_id=game.id, ply=1, uci="e7e5", actor="engine", created_at=datetime(2026, 12, 25, 10, 1))
    )
    session.add(
        GameMoveRow(game_id=game.id, ply=2, uci="g1f3", actor="player", created_at=datetime(2026, 12, 26, 9, 0))
    )
    # Test user excluded from "real".
    usage.record_request(
        TEST_OWNER,
        "skill",
        "s-test",
        "1",
        "test",
        datetime(2026, 12, 15, 10, 0),
        command_kind="help",
        routing_outcome="handled",
    )
    session.commit()

    now = datetime(2026, 12, 26, 10, 0)
    for period in ("month", "year", "all"):
        uncached = usage.dashboard("real", now=now, period=period)
        cached = usage.cached_dashboard("real", now=now, period=period)
        assert cached.totals == uncached.totals
        assert cached.daily == uncached.daily

    dec_point = usage.cached_dashboard("real", now=now, period="all").daily[-1]
    assert dec_point.day == date(2026, 12, 1)
    assert dec_point.users == 3
    assert dec_point.new_users == 2  # owner_new + owner_empty_then_active (not owner_old)
    assert dec_point.launches == 4  # s-dec-act, s-new-1, s-span-day, s-new-2 (not s-cross)
    assert dec_point.engaged_games == 1
    assert dec_point.player_moves == 2

    # First day of a month (no closed days in the current month yet).
    first_of_month = datetime(2026, 12, 1, 10, 0)
    for period in ("month", "year", "all"):
        assert usage.cached_dashboard("real", now=first_of_month, period=period) == usage.dashboard(
            "real", now=first_of_month, period=period
        )


def test_cached_dashboard_stays_exact_on_undo_continued_game_source_upgrade_and_future_month(
    session: Session,
) -> None:
    usage = UsageRepository(session)
    games = GameRepository(session)
    owner = "4" * 64
    yesterday = datetime(2026, 12, 25, 10, 0)
    today = datetime(2026, 12, 26, 10, 0)

    record_action(usage, owner, "s-yday", "1", yesterday)
    game = games.create_game(owner, PlayerColor.WHITE)
    game = games.append_moves(game.id, owner, game.revision, ("e2e4", "e7e5"))
    session.get(GameRow, game.id).last_player_move_at = yesterday
    for move in session.scalars(select(GameMoveRow).where(GameMoveRow.game_id == game.id)).all():
        move.created_at = yesterday
    session.commit()

    # Warm all three periods on Dec 26.
    for period in ("month", "year", "all"):
        usage.cached_dashboard("real", now=today, period=period)
    session.commit()

    # 1) Continuing yesterday's game today must not double-count totals.engaged_games.
    game = games.append_moves(game.id, owner, game.revision, ("g1f3", "b8c6"))
    session.get(GameRow, game.id).last_player_move_at = today
    for move in session.scalars(select(GameMoveRow).where(GameMoveRow.game_id == game.id, GameMoveRow.ply >= 2)).all():
        move.created_at = today
    session.commit()
    for period in ("month", "year", "all"):
        cached = usage.cached_dashboard("real", now=today, period=period)
        uncached = usage.dashboard("real", now=today, period=period)
        assert cached == uncached
        assert cached.totals.engaged_games == 1

    # 2a) Undoing yesterday's move invalidates stale cache snapshots so cached == uncached across month/year/all.
    games.truncate_moves(game.id, owner, game.revision, 0)
    session.commit()
    for period in ("month", "year", "all"):
        cached = usage.cached_dashboard("real", now=today, period=period)
        uncached = usage.dashboard("real", now=today, period=period)
        assert cached == uncached
        assert cached.totals.player_moves == 0
        assert cached.totals.engaged_games == 0

    # 2b) Independently warm a prior-month move (Nov 30) and undo ONLY that move.
    nov_game = games.create_game(owner, PlayerColor.WHITE)
    nov_game = games.append_moves(nov_game.id, owner, nov_game.revision, ("e2e4", "e7e5"))
    nov_day = datetime(2026, 11, 30, 10, 0)
    session.get(GameRow, nov_game.id).last_player_move_at = nov_day
    for move in session.scalars(select(GameMoveRow).where(GameMoveRow.game_id == nov_game.id)).all():
        move.created_at = nov_day
    session.commit()
    for period in ("month", "year", "all"):
        usage.cached_dashboard("real", now=today, period=period)
    session.commit()

    games.truncate_moves(nov_game.id, owner, nov_game.revision, 0)
    session.commit()
    for period in ("month", "year", "all"):
        cached = usage.cached_dashboard("real", now=today, period=period)
        uncached = usage.dashboard("real", now=today, period=period)
        assert cached == uncached
        assert cached.totals.player_moves == 0
        assert cached.totals.engaged_games == 0

    reloaded = games.load(game.id, owner)
    reloaded = games.append_moves(reloaded.id, owner, reloaded.revision, ("d2d4", "d7d5"))
    session.get(GameRow, reloaded.id).last_player_move_at = today
    for move in session.scalars(select(GameMoveRow).where(GameMoveRow.game_id == reloaded.id)).all():
        move.created_at = today
    session.commit()
    for period in ("month", "year", "all"):
        cached = usage.cached_dashboard("real", now=today, period=period)
        uncached = usage.dashboard("real", now=today, period=period)
        assert cached == uncached
        assert cached.totals.player_moves == 1
        assert cached.totals.engaged_games == 1

    # 3) Future-month rows must not leak into an earlier historical `now`'s month bucket,
    #    including when a source has ONLY future-month data.
    future_owner = "5" * 64
    record_action(usage, owner, "s-jan", "1", datetime(2027, 1, 2, 10, 0))
    usage.record_request(
        future_owner,
        "skill",
        "s-jan-test",
        "1",
        "test",
        datetime(2027, 1, 2, 10, 0),
        command_kind="help",
        routing_outcome="handled",
    )
    session.commit()
    dec_all = usage.cached_dashboard("real", now=today, period="all")
    assert dec_all.daily[-1].day == date(2026, 12, 1)
    assert dec_all.daily[-1].actions == 1
    assert usage.cached_dashboard("test", now=today, period="all") == usage.dashboard("test", now=today, period="all")

    # 4) Upgrading an owner from real -> test invalidates cached real/test snapshots.
    usage.record_request(
        owner,
        "skill",
        "s-test-upgrade",
        "1",
        "test",
        today,
        command_kind="help",
        routing_outcome="handled",
    )
    session.commit()
    for source in ("real", "test", "all"):
        for period in ("month", "year", "all"):
            assert usage.cached_dashboard(source, now=today, period=period) == usage.dashboard(
                source, now=today, period=period
            )
