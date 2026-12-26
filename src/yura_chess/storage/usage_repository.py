"""Durable, privacy-safe usage events and aggregate dashboard queries."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from hashlib import sha256
from typing import Literal

from sqlalchemy import case, delete, func, select, text, update
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.orm import Session

from yura_chess.storage.models import UsageDashboardCacheRow, UsageRequestRow, UsageUserRow

TrafficSource = Literal["real", "test"]
DashboardSource = Literal["real", "test", "all"]
ChartPeriod = Literal["month", "year", "all"]

# Timestamps are stored in UTC; a report is only meaningful on the day boundaries
# its readers live by. Both sides of that shift — the Python bounds and the SQL
# grouping — derive from this one value, or a change to it would move the range
# without moving the buckets inside it.
_MOSCOW_OFFSET = timedelta(hours=3)


def _in_moscow(column: str) -> str:
    """The stored UTC column expressed in reporting time, for grouping and bucketing."""
    return f"DATE_ADD({column}, INTERVAL {int(_MOSCOW_OFFSET.total_seconds())} SECOND)"


_DAY_BUCKET = "DATE({moment})"
_MONTH_BUCKET = "DATE_SUB(DATE({moment}), INTERVAL DAYOFMONTH({moment}) - 1 DAY)"
_DASHBOARD_CACHE_SCHEMA_VERSION = 4

_ACTION_KINDS = (
    "help",
    "position_query",
    "game_fact",
    "level_query",
    "results",
    "level",
    "training",
    "review",
    "puzzle",
    "feedback",
    "preference",
    "rematch",
    "color_choice",
    "claim_draw",
    "undo",
    "resign",
    "continue",
    "board_setup",
    "screen",
    "orientation",
    "why",
    "persona",
    "navigate_back",
    "move",
)


def _action_filter(alias: str) -> str:
    kinds = ", ".join(f"'{kind}'" for kind in _ACTION_KINDS)
    return (
        f"(({alias}.routing_outcome = 'handled' AND {alias}.command_kind IN ({kinds})"
        f" AND ({alias}.command_kind <> 'move' OR {alias}.resolution_status = 'resolved'))"
        f" OR ({alias}.command_kind = 'illegal_move' AND {alias}.routing_outcome = 'illegal_move'))"
    )


@dataclass(frozen=True, slots=True)
class UsageTotals:
    launches: int
    actions: int
    users: int
    sessions: int
    engaged_games: int
    player_moves: int
    finished_games: int
    puzzle_plays: int


@dataclass(frozen=True, slots=True)
class DailyUsage:
    day: date
    launches: int = 0
    actions: int = 0
    users: int = 0
    new_users: int = 0
    returning_users: int = 0
    sessions: int = 0
    player_moves: int = 0
    engaged_games: int = 0
    puzzle_plays: int = 0


@dataclass(frozen=True, slots=True)
class DashboardSnapshot:
    source: DashboardSource
    period: ChartPeriod
    generated_at: datetime
    totals: UsageTotals
    daily: tuple[DailyUsage, ...]


class UsageRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def record_request(
        self,
        owner_key: str,
        skill_id: str,
        session_id: str,
        message_id: str,
        source: TrafficSource,
        created_at: datetime,
        release_id: str = "unknown",
        command_kind: str | None = None,
        resolution_status: str | None = None,
        routing_outcome: str | None = None,
    ) -> None:
        """Upsert one user and one idempotent request event without raw identifiers."""
        upgraded_to_test = False
        if source == "test":
            existing = self._session.get(UsageUserRow, owner_key)
            upgraded_to_test = existing is not None and existing.traffic_source == "real"
        user = insert(UsageUserRow).values(
            owner_key=owner_key,
            traffic_source=source,
            first_seen_at=created_at,
            last_seen_at=created_at,
        )
        self._session.execute(
            user.on_duplicate_key_update(
                traffic_source=case(
                    (user.inserted.traffic_source == "test", "test"),
                    else_=UsageUserRow.traffic_source,
                ),
                first_seen_at=case(
                    (user.inserted.first_seen_at < UsageUserRow.first_seen_at, user.inserted.first_seen_at),
                    else_=UsageUserRow.first_seen_at,
                ),
                last_seen_at=case(
                    (user.inserted.last_seen_at > UsageUserRow.last_seen_at, user.inserted.last_seen_at),
                    else_=UsageUserRow.last_seen_at,
                ),
            )
        )
        if upgraded_to_test:
            # Reclassifying a previously real owner shifts their entire history
            # from real to test, so cached real/test snapshots must rebuild.
            self._session.execute(
                delete(UsageDashboardCacheRow)
                .where(UsageDashboardCacheRow.source.in_(("real", "test")))
                .execution_options(synchronize_session="fetch")
            )

        request = insert(UsageRequestRow).values(
            request_key=request_key(skill_id, session_id, message_id),
            owner_key=owner_key,
            session_key=_key(skill_id, session_id),
            release_id=release_id[:128],
            command_kind=command_kind,
            resolution_status=resolution_status,
            routing_outcome=routing_outcome,
            created_at=created_at,
        )
        self._session.execute(
            request.on_duplicate_key_update(
                release_id=case(
                    (request.inserted.release_id != "unknown", request.inserted.release_id),
                    else_=UsageRequestRow.release_id,
                ),
                command_kind=func.coalesce(request.inserted.command_kind, UsageRequestRow.command_kind),
                resolution_status=func.coalesce(
                    request.inserted.resolution_status,
                    UsageRequestRow.resolution_status,
                ),
                routing_outcome=func.coalesce(request.inserted.routing_outcome, UsageRequestRow.routing_outcome),
                created_at=case(
                    (request.inserted.created_at < UsageRequestRow.created_at, request.inserted.created_at),
                    else_=UsageRequestRow.created_at,
                ),
            )
        )

    def mark_player_move(self, key: str, owner_key: str, accepted_at: datetime) -> None:
        self._session.execute(
            update(UsageRequestRow)
            .where(
                UsageRequestRow.request_key == key,
                UsageRequestRow.owner_key == owner_key,
                UsageRequestRow.player_move_at.is_(None),
            )
            .values(player_move_at=accepted_at)
        )

    def claim_review_prompt(self, owner_key: str, claimed_at: datetime | None = None) -> bool:
        now = claimed_at or datetime.now(UTC).replace(tzinfo=None)
        result = self._session.execute(
            text(
                """
                UPDATE usage_users u
                SET u.review_prompted_at = :claimed_at,
                    u.review_prompt_count = u.review_prompt_count + 1
                WHERE u.owner_key = :owner_key
                  AND u.traffic_source = 'real'
                  AND u.review_prompts_disabled = 0
                  AND u.review_prompt_count < 2
                  AND (u.review_prompted_at IS NULL OR u.review_prompted_at <= :cutoff)
                  AND (
                    EXISTS (
                      SELECT 1
                      FROM games g
                      JOIN game_moves m ON m.game_id = g.id AND m.actor = 'player'
                      WHERE g.owner_key = u.owner_key
                        AND g.status = 'finished'
                    )
                    OR EXISTS (
                      SELECT 1
                      FROM puzzle_profiles p
                      WHERE p.owner_key = u.owner_key
                        AND p.clean_streak >= 3
                    )
                  )
                """
            ),
            {"owner_key": owner_key, "claimed_at": now, "cutoff": now - timedelta(days=30)},
        )
        return int(getattr(result, "rowcount", 0)) == 1

    def claim_daily_nudge(
        self,
        owner_key: str,
        today_msk: date,
        today_daily_id: str,
        request_key: str,
        placement: str,
    ) -> bool:
        """Atomically claim one daily-puzzle discovery nudge for this Moscow day.

        Rules:
        - Blocked once today's main Moscow attempt (`YYYYMMDD:<id>`) is solved or failed.
        - At most one nudge per Moscow day across all placements.
        - Track ignored prior days: if two consecutive nudged days close without opening
          that day's daily puzzle, pause for three Moscow days (D+1..D+3) and resume on
          D+4 without mutating state during the pause window.
        """
        user = self._session.scalars(
            select(UsageUserRow).where(UsageUserRow.owner_key == owner_key).with_for_update()
        ).one_or_none()
        if user is None:
            return False
        # Today's Moscow main daily attempt blocks nudging once solved or failed.
        finished_today = self._session.execute(
            text(
                "SELECT 1 FROM puzzle_attempts "
                "WHERE owner_key = :owner AND puzzle_id = :pid AND status IN ('solved', 'failed') LIMIT 1"
            ),
            {"owner": owner_key, "pid": today_daily_id},
        ).first()
        if finished_today is not None:
            return False
        if user.daily_nudge_day is not None and user.daily_nudge_day >= today_msk:
            return False

        if user.daily_nudge_day is None:
            ignored = 0
        else:
            prev_prefix = f"{user.daily_nudge_day:%Y%m%d}:%"
            opened_prev = self._session.execute(
                text("SELECT 1 FROM puzzle_attempts WHERE owner_key = :owner AND puzzle_id LIKE :prefix LIMIT 1"),
                {"owner": owner_key, "prefix": prev_prefix},
            ).first()
            ignored = 0 if opened_prev is not None else user.daily_nudge_ignored_streak + 1

        if ignored >= 2 and user.daily_nudge_day is not None and today_msk < user.daily_nudge_day + timedelta(days=4):
            return False

        user.daily_nudge_day = today_msk
        user.daily_nudge_ignored_streak = 0 if ignored >= 2 else ignored
        self._session.execute(
            update(UsageRequestRow)
            .where(
                UsageRequestRow.request_key == request_key,
                UsageRequestRow.owner_key == owner_key,
                UsageRequestRow.daily_prompt_kind.is_(None),
            )
            .values(daily_prompt_kind=placement)
        )
        self._session.flush()
        return True

    def disable_review_prompts(self, owner_key: str) -> None:
        self._session.execute(
            text("UPDATE usage_users SET review_prompts_disabled = 1 WHERE owner_key = :owner_key"),
            {"owner_key": owner_key},
        )

    def dashboard(
        self,
        source: DashboardSource,
        now: datetime | None = None,
        period: ChartPeriod = "month",
    ) -> DashboardSnapshot:
        if now is None:
            return self.cached_dashboard(source, period=period)
        generated_at = now or datetime.utcnow()
        reporting_day = _moscow_day(generated_at)
        chart = (
            self._daily(source, reporting_day - timedelta(days=29), 30)
            if period == "month"
            else self._monthly(source, reporting_day, limited=period == "year")
        )
        return DashboardSnapshot(
            source=source,
            period=period,
            generated_at=generated_at,
            totals=self._totals(source, _period_cutoff(generated_at, period)),
            daily=chart,
        )

    def cached_dashboard(
        self, source: DashboardSource, now: datetime | None = None, period: ChartPeriod = "month"
    ) -> DashboardSnapshot:
        generated_at = now or datetime.now(UTC).replace(tzinfo=None)
        reporting_day = _moscow_day(generated_at)
        today = _utc_start(reporting_day)
        history = self._history(source, period, reporting_day)
        current = self._incremental_totals(source, today, _period_cutoff(generated_at, period))
        totals = UsageTotals(**{name: history.totals[name] + value for name, value in asdict(current).items()})
        buckets = {date.fromisoformat(day): dict(values) for day, values in history.buckets.items()}
        end_month = reporting_day.replace(day=1)
        next_month = _utc_start(_add_months(end_month, 1))
        if period == "month" or reporting_day == end_month:
            chart_bucket = _DAY_BUCKET if period == "month" else _MONTH_BUCKET
            live_before = None if period == "month" else next_month
            buckets.update(self._buckets(source, chart_bucket, reporting_day, before=live_before))
        else:
            additive, live_month = self._incremental_month_bucket(source, end_month, today, next_month)
            current_month = dict(buckets.get(end_month, {}))
            for key, value in additive.items():
                current_month[key] = current_month.get(key, 0) + value
            for key, value in live_month.items():
                current_month[key] = value
            returning = self._returning_players(source, _MONTH_BUCKET, _utc_start(end_month), next_month).get(end_month)
            if returning is not None:
                current_month["returning_users"] = returning
            else:
                current_month.pop("returning_users", None)
            if any(current_month.values()):
                buckets[end_month] = current_month
            else:
                buckets.pop(end_month, None)
        points: list[DailyUsage] = []
        if period == "month":
            days = (reporting_day - timedelta(days=29 - offset) for offset in range(30))
            points = [DailyUsage(day=day, **buckets.get(day, {})) for day in days]
        else:
            month = _add_months(end_month, -11) if period == "year" else min(buckets, default=end_month)
            while month <= end_month:
                points.append(DailyUsage(day=month, **buckets.get(month, {})))
                month = _add_months(month, 1)
        return DashboardSnapshot(source, period, generated_at, totals, tuple(points))

    def warm_dashboard_cache(
        self, source: DashboardSource, now: datetime | None = None, period: ChartPeriod = "month"
    ) -> None:
        reporting_day = _moscow_day(now or datetime.now(UTC).replace(tzinfo=None))
        self._history(source, period, reporting_day)

    def _history(self, source: DashboardSource, period: ChartPeriod, reporting_day: date) -> UsageDashboardCacheRow:
        cached = self._session.get(UsageDashboardCacheRow, (source, period), populate_existing=True)
        if (
            cached is not None
            and cached.reporting_day == reporting_day
            and cached.schema_version == _DASHBOARD_CACHE_SCHEMA_VERSION
        ):
            return cached
        cutoff = _period_cutoff(datetime.combine(reporting_day, time.min), period)
        today = _utc_start(reporting_day)
        chart_bucket = _DAY_BUCKET if period == "month" else _MONTH_BUCKET
        historical_totals = asdict(self._totals(source, cutoff, before=today))
        historical_totals["engaged_games"] = 0
        historical_totals["finished_games"] = 0
        month = reporting_day.replace(day=1)
        start = (
            reporting_day - timedelta(days=29)
            if period == "month"
            else _add_months(month, -11)
            if period == "year"
            else None
        )
        buckets = self._buckets(source, chart_bucket, start, before=today)
        values = {
            "reporting_day": reporting_day,
            "schema_version": _DASHBOARD_CACHE_SCHEMA_VERSION,
            "totals": historical_totals,
            "buckets": {day.isoformat(): values for day, values in buckets.items()},
        }
        statement = insert(UsageDashboardCacheRow).values(source=source, period=period, **values)
        self._session.execute(statement.on_duplicate_key_update(**values))
        if cached is not None:
            self._session.expire(cached)
        return UsageDashboardCacheRow(source=source, period=period, **values)

    def _returning_players(
        self, source: DashboardSource, bucket: str, since: datetime | None, before: datetime | None
    ) -> dict[date, int]:
        source_filter = "" if source == "all" else " AND u.traffic_source = :source"
        upper_bound = " AND player_move_at < :before" if before is not None else ""
        active_owners = (
            f" AND r.owner_key IN (SELECT owner_key FROM usage_requests WHERE player_move_at >= :since{upper_bound})"
            if since is not None
            else ""
        )
        live_filter = " AND played_at >= :since" if since is not None else ""
        request_bound = " AND r.player_move_at < :before" if before is not None else ""
        report_date = bucket.format(moment=_in_moscow("played_at"))
        statement = text(f"""
            WITH playing_sessions AS (
                SELECT r.owner_key, r.session_key, MIN(r.player_move_at) AS played_at
                FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
                WHERE r.player_move_at IS NOT NULL{request_bound}{source_filter}{active_owners}
                GROUP BY r.owner_key, r.session_key
            ), ranked_sessions AS (
                SELECT owner_key, played_at,
                       ROW_NUMBER() OVER (PARTITION BY owner_key ORDER BY played_at, session_key) AS position
                FROM playing_sessions
            )
            SELECT {report_date} AS event_day, COUNT(DISTINCT owner_key) AS returned
            FROM ranked_sessions WHERE position > 1{live_filter} GROUP BY event_day
        """)
        parameters = {"source": source, "since": since, "before": before}
        return {
            row["event_day"]: int(row["returned"]) for row in self._session.execute(statement, parameters).mappings()
        }

    def _incremental_totals(self, source: DashboardSource, today: datetime, cutoff: datetime | None) -> UsageTotals:
        source_filter = "" if source == "all" else " AND u.traffic_source = :source"
        previous_source = "" if source == "all" else " AND prior_u.traffic_source = :source"
        previous_time = "" if cutoff is None else " AND prior.created_at >= :cutoff"
        engaged_time = "" if cutoff is None else " AND g.last_player_move_at >= :cutoff"
        finish_time = "" if cutoff is None else " AND g.updated_at >= :cutoff"
        action = _action_filter("r")
        prior_action = _action_filter("prior")
        statement = text(
            f"""
            SELECT
              (SELECT COUNT(DISTINCT r.session_key)
               FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE r.created_at >= :today{source_filter} AND NOT EXISTS (
                 SELECT 1 FROM usage_requests prior FORCE INDEX (ix_usage_requests_session_created)
                 JOIN usage_users prior_u ON prior_u.owner_key = prior.owner_key
                 WHERE prior.session_key = r.session_key AND prior.created_at < :today{previous_source}
               )) AS launches,
              (SELECT COUNT(*) FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE r.created_at >= :today AND {action}{source_filter}) AS actions,
              (SELECT COUNT(DISTINCT r.owner_key) FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE r.created_at >= :today AND {action}{source_filter} AND NOT EXISTS (
                 SELECT 1 FROM usage_requests prior FORCE INDEX (ix_usage_requests_owner_created)
                 WHERE prior.owner_key = r.owner_key
                 AND prior.created_at < :today{previous_time} AND {prior_action}
               )) AS users,
              (SELECT COUNT(DISTINCT r.session_key)
               FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE r.created_at >= :today AND {action}{source_filter} AND NOT EXISTS (
                 SELECT 1 FROM usage_requests prior FORCE INDEX (ix_usage_requests_session_created)
                 JOIN usage_users prior_u ON prior_u.owner_key = prior.owner_key
                 WHERE prior.session_key = r.session_key AND prior.created_at < :today
                 {previous_time}{previous_source} AND {prior_action}
               )) AS sessions,
              (SELECT COUNT(*) FROM games g JOIN usage_users u ON u.owner_key = g.owner_key
               WHERE g.last_player_move_at IS NOT NULL{source_filter}{engaged_time}) AS engaged_games,
              (SELECT COUNT(*) FROM game_moves m JOIN games g ON g.id = m.game_id
               JOIN usage_users u ON u.owner_key = g.owner_key
               WHERE m.actor = 'player' AND m.created_at >= :today{source_filter}) AS player_moves,
              (SELECT COUNT(*) FROM games g JOIN usage_users u ON u.owner_key = g.owner_key
               WHERE g.status IN ('finished', 'resigned'){source_filter}{finish_time}) AS finished_games,
              (SELECT COUNT(*) FROM puzzle_attempts p JOIN usage_users u ON u.owner_key = p.owner_key
               WHERE p.created_at >= :today{source_filter}) AS puzzle_plays
            """
        )
        parameters: dict[str, object] = {"today": today}
        if source != "all":
            parameters["source"] = source
        if cutoff is not None:
            parameters["cutoff"] = cutoff
        row = self._session.execute(statement, parameters).mappings().one()
        return UsageTotals(**{name: int(row[name]) for name in UsageTotals.__dataclass_fields__})

    def _incremental_month_bucket(
        self,
        source: DashboardSource,
        end_month: date,
        today: datetime,
        next_month: datetime,
    ) -> tuple[dict[str, int], dict[str, int]]:
        """Return (append-only today delta, full-month live metrics) for the open month.

        Append-only `usage_requests` metrics only scan today's rows and add to
        the cached closed days. Mutable `game_moves` and fast `puzzle_attempts`
        metrics read the current month directly so undoing a prior day's move
        never leaves stale counts behind.
        """
        source_filter = "" if source == "all" else " AND u.traffic_source = :source"
        previous_source = "" if source == "all" else " AND prior_u.traffic_source = :source"
        action_r = _action_filter("r")
        action_prior = _action_filter("prior")
        params: dict[str, object] = {
            "month_start": _utc_start(end_month),
            "today": today,
            "next_month": next_month,
        }
        if source != "all":
            params["source"] = source

        def scalar(query: str) -> int:
            return int(self._session.execute(text(query), params).scalar_one())

        additive = {
            "actions": scalar(
                f"""
                SELECT COUNT(*)
                FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                JOIN usage_users u ON u.owner_key = r.owner_key
                WHERE r.created_at >= :today AND r.created_at < :next_month AND {action_r}{source_filter}
                """
            ),
            "users": scalar(
                f"""
                SELECT COUNT(*)
                FROM (
                    SELECT DISTINCT r.owner_key
                    FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                    JOIN usage_users u ON u.owner_key = r.owner_key
                    WHERE r.created_at >= :today AND r.created_at < :next_month AND {action_r}{source_filter}
                ) w
                LEFT JOIN usage_requests prior FORCE INDEX (ix_usage_requests_owner_created)
                  ON prior.owner_key = w.owner_key
                 AND prior.created_at >= :month_start
                 AND prior.created_at < :today
                 AND {action_prior}
                WHERE prior.owner_key IS NULL
                """
            ),
            "new_users": scalar(
                f"""
                SELECT COUNT(*)
                FROM (
                    SELECT DISTINCT r.owner_key
                    FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                    JOIN usage_users u ON u.owner_key = r.owner_key
                    WHERE r.created_at >= :today AND r.created_at < :next_month AND {action_r}{source_filter}
                ) w
                LEFT JOIN usage_requests prior FORCE INDEX (ix_usage_requests_owner_created)
                  ON prior.owner_key = w.owner_key
                 AND prior.created_at < :today
                 AND {action_prior}
                WHERE prior.owner_key IS NULL
                """
            ),
            "sessions": scalar(
                f"""
                SELECT COUNT(*)
                FROM (
                    SELECT DISTINCT r.session_key
                    FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                    JOIN usage_users u ON u.owner_key = r.owner_key
                    WHERE r.created_at >= :today AND r.created_at < :next_month AND {action_r}{source_filter}
                ) s
                LEFT JOIN (
                    usage_requests prior FORCE INDEX (ix_usage_requests_session_created)
                    JOIN usage_users prior_u ON prior_u.owner_key = prior.owner_key
                ) ON prior.session_key = s.session_key
                 AND prior.created_at >= :month_start
                 AND prior.created_at < :today
                 {previous_source}
                 AND {action_prior}
                WHERE prior.session_key IS NULL
                """
            ),
            "launches": scalar(
                f"""
                SELECT COUNT(*)
                FROM (
                    SELECT DISTINCT r.session_key, r.owner_key
                    FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                    JOIN usage_users u ON u.owner_key = r.owner_key
                    WHERE r.created_at >= :today AND r.created_at < :next_month{source_filter}
                ) s
                LEFT JOIN usage_requests prior FORCE INDEX (ix_usage_requests_session_created)
                  ON prior.session_key = s.session_key
                 AND prior.owner_key = s.owner_key
                 AND prior.created_at < :today
                WHERE prior.session_key IS NULL
                """
            ),
        }
        moves_row = (
            self._session.execute(
                text(
                    f"""
                    SELECT COUNT(*) AS player_moves, COUNT(DISTINCT g.id) AS engaged_games
                    FROM game_moves m
                    JOIN games g ON g.id = m.game_id
                    JOIN usage_users u ON u.owner_key = g.owner_key
                    WHERE m.actor = 'player'
                      AND m.created_at >= :month_start
                      AND m.created_at < :next_month{source_filter}
                    """
                ),
                params,
            )
            .mappings()
            .one()
        )
        live_month = {
            "player_moves": int(moves_row["player_moves"]),
            "engaged_games": int(moves_row["engaged_games"]),
            "puzzle_plays": scalar(
                f"""
                SELECT COUNT(*)
                FROM puzzle_attempts p
                JOIN usage_users u ON u.owner_key = p.owner_key
                WHERE p.created_at >= :month_start AND p.created_at < :next_month{source_filter}
                """
            ),
        }
        return additive, live_month

    def _totals(
        self, source: DashboardSource, cutoff: datetime | None, *, before: datetime | None = None
    ) -> UsageTotals:
        source_filter = "" if source == "all" else " AND u.traffic_source = :source"

        def window(column: str) -> str:
            lower = "" if cutoff is None else f" AND {column} >= :cutoff"
            upper = "" if before is None else f" AND {column} < :before"
            return lower + upper

        request_time = window("r.created_at")
        launch_time = window("r.created_at")
        previous_source = "" if source == "all" else " AND prior_u.traffic_source = :source"
        launch_before = (
            " AND NOT EXISTS ("
            "SELECT 1 FROM usage_requests prior "
            "JOIN usage_users prior_u ON prior_u.owner_key = prior.owner_key "
            f"WHERE prior.session_key = r.session_key AND prior.created_at < :cutoff{previous_source})"
            if cutoff is not None
            else ""
        )
        move_time = window("m.created_at")
        finish_time = window("g.updated_at")
        puzzle_time = window("p.created_at")
        action = _action_filter("r")
        statement = text(
            f"""
            SELECT
              (SELECT COUNT(DISTINCT r.session_key)
               FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE 1=1{source_filter}{launch_time}
               {launch_before}) AS launches,
              (SELECT COUNT(*) FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE {action}{source_filter}{request_time}) AS actions,
              (SELECT COUNT(DISTINCT r.owner_key) FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE {action}{source_filter}{request_time}) AS users,
              (SELECT COUNT(DISTINCT r.session_key)
               FROM usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key
               WHERE {action}{source_filter}{request_time}) AS sessions,
              (SELECT COUNT(*) FROM games g JOIN usage_users u ON u.owner_key = g.owner_key
               WHERE g.last_player_move_at IS NOT NULL{source_filter}
               {window("g.last_player_move_at")}) AS engaged_games,
              (SELECT COUNT(*) FROM game_moves m JOIN games g ON g.id = m.game_id
               JOIN usage_users u ON u.owner_key = g.owner_key
               WHERE m.actor = 'player'{source_filter}{move_time}) AS player_moves,
              (SELECT COUNT(*) FROM games g JOIN usage_users u ON u.owner_key = g.owner_key
               WHERE g.status IN ('finished', 'resigned'){source_filter}{finish_time}) AS finished_games,
              (SELECT COUNT(*) FROM puzzle_attempts p JOIN usage_users u ON u.owner_key = p.owner_key
               WHERE 1=1{source_filter}{puzzle_time}) AS puzzle_plays
            """
        )
        parameters: dict[str, object] = {}
        if source != "all":
            parameters["source"] = source
        if cutoff is not None:
            parameters["cutoff"] = cutoff
        if before is not None:
            parameters["before"] = before
        row = self._session.execute(statement, parameters).mappings().one()
        return UsageTotals(**{field: int(row[field]) for field in UsageTotals.__dataclass_fields__})

    def _buckets(
        self, source: DashboardSource, bucket: str, start: date | None, *, before: datetime | None = None
    ) -> dict[date, dict[str, int]]:
        """Every charted metric grouped by the given time bucket, keyed by its first day."""
        source_filter = "" if source == "all" else " AND u.traffic_source = :source"
        parameters: dict[str, object] = {}
        if source != "all":
            parameters["source"] = source
        if start is not None:
            parameters["start"] = _utc_start(start)
        if before is not None:
            parameters["before"] = before
        buckets: dict[date, dict[str, int]] = {}

        def collect(column: str, tables: str, condition: str, metrics: str) -> None:
            time_filter = "" if start is None else f" AND {column} >= :start"
            if before is not None:
                time_filter += f" AND {column} < :before"
            rows = self._session.execute(
                text(
                    f"""
                    SELECT {bucket.format(moment=_in_moscow(column))} bucket, {metrics}
                    FROM {tables}
                    WHERE 1=1{condition}{source_filter}{time_filter}
                    GROUP BY bucket
                    """
                ),
                parameters,
            ).mappings()
            for row in rows:
                values = buckets.setdefault(row["bucket"], {})
                values.update({name: int(count) for name, count in row.items() if name != "bucket"})

        if start is not None:
            # Range-scan only the bounded window and verify prior absence via
            # indexed NOT EXISTS so MariaDB never falls back to a full scan of
            # `usage_requests` on monthly/all live refreshes.
            window_time = " AND r.created_at >= :start"
            if before is not None:
                window_time += " AND r.created_at < :before"
            action_r = _action_filter("r")
            action_prior = _action_filter("prior")

            def collect_raw(query: str) -> None:
                for row in self._session.execute(text(query), parameters).mappings():
                    values = buckets.setdefault(row["bucket"], {})
                    values.update({name: int(count) for name, count in row.items() if name != "bucket"})

            collect_raw(
                f"""
                SELECT {bucket.format(moment=_in_moscow("r.created_at"))} bucket,
                       COUNT(*) actions,
                       COUNT(DISTINCT r.owner_key) users,
                       COUNT(DISTINCT r.session_key) sessions
                FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                JOIN usage_users u ON u.owner_key = r.owner_key
                WHERE 1=1 AND {action_r}{source_filter}{window_time}
                GROUP BY bucket
                """
            )
            collect_raw(
                f"""
                SELECT {bucket.format(moment=_in_moscow("w.first_at"))} bucket,
                       COUNT(*) new_users
                FROM (
                    SELECT r.owner_key, MIN(r.created_at) first_at
                    FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                    JOIN usage_users u ON u.owner_key = r.owner_key
                    WHERE 1=1 AND {action_r}{source_filter}{window_time}
                    GROUP BY r.owner_key
                ) w
                LEFT JOIN usage_requests prior FORCE INDEX (ix_usage_requests_owner_created)
                  ON prior.owner_key = w.owner_key
                 AND prior.created_at < :start
                 AND {action_prior}
                WHERE prior.owner_key IS NULL
                GROUP BY bucket
                """
            )
            collect_raw(
                f"""
                SELECT {bucket.format(moment=_in_moscow("s.launched_at"))} bucket,
                       COUNT(*) launches
                FROM (
                    SELECT r.session_key, r.owner_key, MIN(r.created_at) launched_at
                    FROM usage_requests r FORCE INDEX (ix_usage_requests_created_owner)
                    JOIN usage_users u ON u.owner_key = r.owner_key
                    WHERE 1=1{source_filter}{window_time}
                    GROUP BY r.session_key, r.owner_key
                ) s
                LEFT JOIN usage_requests prior FORCE INDEX (ix_usage_requests_session_created)
                  ON prior.session_key = s.session_key
                 AND prior.owner_key = s.owner_key
                 AND prior.created_at < :start
                WHERE prior.session_key IS NULL
                GROUP BY bucket
                """
            )
        else:
            first_bucket = bucket.format(moment=_in_moscow("a.first_at"))
            active_bucket = bucket.format(moment=_in_moscow("r.created_at"))
            first_actions = (
                "(SELECT r0.owner_key, MIN(r0.created_at) first_at FROM usage_requests r0"
                f" WHERE {_action_filter('r0')} GROUP BY r0.owner_key) a"
            )
            collect(
                "r.created_at",
                "usage_requests r JOIN usage_users u ON u.owner_key = r.owner_key "
                f"JOIN {first_actions} ON a.owner_key = r.owner_key",
                f" AND {_action_filter('r')}",
                "COUNT(*) actions, COUNT(DISTINCT r.owner_key) users, COUNT(DISTINCT r.session_key) sessions,"
                f" COUNT(DISTINCT CASE WHEN {first_bucket} = {active_bucket} THEN r.owner_key END) new_users",
            )
            collect(
                "s.launched_at",
                "(SELECT r0.session_key, r0.owner_key, MIN(r0.created_at) launched_at "
                "FROM usage_requests r0 GROUP BY r0.session_key, r0.owner_key) s "
                "JOIN usage_users u ON u.owner_key = s.owner_key",
                "",
                "COUNT(*) launches",
            )
        collect(
            "m.created_at",
            "game_moves m JOIN games g ON g.id = m.game_id JOIN usage_users u ON u.owner_key = g.owner_key",
            " AND m.actor = 'player'",
            "COUNT(*) player_moves, COUNT(DISTINCT g.id) engaged_games",
        )
        collect(
            "p.created_at",
            "puzzle_attempts p JOIN usage_users u ON u.owner_key = p.owner_key",
            "",
            "COUNT(*) puzzle_plays",
        )
        since = _utc_start(start) if start is not None else None
        for day, count in self._returning_players(source, bucket, since, before).items():
            buckets.setdefault(day, {})["returning_users"] = count
        return buckets

    def _daily(self, source: DashboardSource, start: date, day_count: int) -> tuple[DailyUsage, ...]:
        buckets = self._buckets(source, _DAY_BUCKET, start)
        days = (start + timedelta(days=offset) for offset in range(day_count))
        return tuple(DailyUsage(day=day, **buckets.get(day, {})) for day in days)

    def _monthly(self, source: DashboardSource, end: date, *, limited: bool) -> tuple[DailyUsage, ...]:
        end_month = date(end.year, end.month, 1)
        start = _add_months(end_month, -11) if limited else None
        next_month = _utc_start(_add_months(end_month, 1))
        buckets = self._buckets(source, _MONTH_BUCKET, start, before=next_month)
        months: list[DailyUsage] = []
        month = start or min(buckets, default=end_month)
        while month <= end_month:
            months.append(DailyUsage(day=month, **buckets.get(month, {})))
            month = _add_months(month, 1)
        return tuple(months)


def _key(*parts: str) -> str:
    return sha256("\0".join(parts).encode()).hexdigest()


def request_key(skill_id: str, session_id: str, message_id: str) -> str:
    """Return the privacy-safe durable key shared by usage and retained transcripts."""
    return _key(skill_id, session_id, message_id)


def _add_months(value: date, count: int) -> date:
    month_index = value.year * 12 + value.month - 1 + count
    return date(month_index // 12, month_index % 12 + 1, 1)


def _period_cutoff(generated_at: datetime, period: ChartPeriod) -> datetime | None:
    if period == "all":
        return None
    reporting_day = _moscow_day(generated_at)
    start = reporting_day - timedelta(days=29) if period == "month" else _add_months(reporting_day.replace(day=1), -11)
    return _utc_start(start)


def _moscow_day(utc_value: datetime) -> date:
    return (utc_value + _MOSCOW_OFFSET).date()


def _utc_start(moscow_day: date) -> datetime:
    return datetime.combine(moscow_day, time.min) - _MOSCOW_OFFSET
