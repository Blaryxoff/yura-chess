"""SQLAlchemy models. Column types are chosen for MariaDB 11.4 / InnoDB."""

from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (
    CHAR,
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

OWNER_KEY_LENGTH = 64
FINGERPRINT_LENGTH = 64
TRANSCRIPT_TEXT_LENGTH = 255
RELEASE_ID_LENGTH = 128
POSITION_HASH_LENGTH = 64
IMAGE_ID_LENGTH = 128
PUZZLE_ID_LENGTH = 16


class Base(DeclarativeBase):
    pass


class GameRow(Base):
    __tablename__ = "games"
    __table_args__ = (
        Index(
            "ix_games_owner_status_last_player_move",
            "owner_key",
            "status",
            "last_player_move_at",
            "created_at",
            "id",
        ),
        Index("ix_games_last_player_move_owner", "last_player_move_at", "owner_key"),
    )

    id: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), index=True)
    status: Mapped[str] = mapped_column(String(16))
    player_color: Mapped[str] = mapped_column(String(5))
    initial_fen: Mapped[str] = mapped_column(String(100))
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    engine_skill_level: Mapped[int] = mapped_column(SmallInteger)
    engine_move_time_ms: Mapped[int] = mapped_column(Integer)
    mode: Mapped[str] = mapped_column(Enum("game", "training", name="game_mode"), server_default="game")
    hint_stage: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    last_player_move_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    moves: Mapped[list[GameMoveRow]] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        order_by="GameMoveRow.ply",
        lazy="selectin",
    )
    pending_engine_turn: Mapped[PendingEngineTurnRow | None] = relationship(
        back_populates="game",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class GameMoveRow(Base):
    __tablename__ = "game_moves"
    __table_args__ = (Index("ix_game_moves_created_actor_game", "created_at", "actor", "game_id"),)

    game_id: Mapped[str] = mapped_column(CHAR(36), ForeignKey("games.id", ondelete="CASCADE"), primary_key=True)
    ply: Mapped[int] = mapped_column(Integer, primary_key=True)
    uci: Mapped[str] = mapped_column(String(5))
    actor: Mapped[str] = mapped_column(String(6))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    game: Mapped[GameRow] = relationship(back_populates="moves")


class PendingEngineTurnRow(Base):
    """At most one unfinished engine reply per game."""

    __tablename__ = "pending_engine_turns"

    game_id: Mapped[str] = mapped_column(CHAR(36), ForeignKey("games.id", ondelete="CASCADE"), primary_key=True)
    token: Mapped[str] = mapped_column(CHAR(36))
    player_move_uci: Mapped[str] = mapped_column(String(5))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    game: Mapped[GameRow] = relationship(back_populates="pending_engine_turn")


class AsrTranscriptRow(Base):
    """Corpus row for improving speech recognition.

    Deliberately narrow: the normalised utterance, what the resolver made of it
    and the pseudonymous owner. No audio, no token, no raw webhook payload and no
    direct Alice identifier is representable here.
    """

    __tablename__ = "asr_transcripts"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), index=True)
    request_key: Mapped[str | None] = mapped_column(CHAR(64), index=True)
    normalized_text: Mapped[str] = mapped_column(String(TRANSCRIPT_TEXT_LENGTH))
    outcome: Mapped[str] = mapped_column(String(16))
    # Percent rather than a float: the corpus is aggregated, not recomputed.
    confidence_percent: Mapped[int] = mapped_column(SmallInteger)
    candidate_count: Mapped[int] = mapped_column(SmallInteger)
    legal_move_count: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class BoardImageCacheRow(Base):
    """Which Yandex resource already holds the picture of a rendered position.

    Only the mapping and its timestamps live here — never the PNG itself, which
    exists solely in memory for the duration of one request.
    """

    __tablename__ = "board_image_cache"

    position_hash: Mapped[str] = mapped_column(CHAR(POSITION_HASH_LENGTH), primary_key=True)
    image_id: Mapped[str] = mapped_column(String(IMAGE_ID_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    # Bumped on every cache hit so eviction can drop the least recently used.
    last_used_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class PlayerPreferencesRow(Base):
    """One durable preference row per owner.

    The owner key is the primary key, so a second row for the same owner is
    impossible. The allowed values and the defaults repeat
    `yura_chess.domain.preferences`; the repository is the only translator
    between the two, and a test pins them to each other.
    """

    __tablename__ = "player_preferences"

    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), primary_key=True)
    detail_level: Mapped[str] = mapped_column(
        Enum("brief", "normal", "detailed", name="player_detail_level"),
        server_default="normal",
    )
    pause_style: Mapped[str] = mapped_column(
        Enum("normal", "extended", name="player_pause_style"),
        server_default="normal",
    )
    notation_style: Mapped[str] = mapped_column(
        Enum("full", "short", name="player_notation_style"),
        server_default="full",
    )
    board_orientation: Mapped[str] = mapped_column(
        Enum("player", "white", "black", name="player_board_orientation"),
        server_default="player",
    )
    default_mode: Mapped[str] = mapped_column(
        Enum("game", "training", name="player_default_mode"),
        server_default="game",
    )
    sounds_enabled: Mapped[bool] = mapped_column(Boolean, server_default="1")
    engine_skill_level: Mapped[int | None] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class AnalysisCheckpointRow(Base):
    """One valued player move, keyed by the game and the ply it follows.

    The composite primary key makes a repeated request rewrite the same row
    instead of adding another one, and the cascade removes the whole valuation
    with its game. The quality of a move is not stored: it is derived from
    `centipawn_loss` and the fixed thresholds in `yura_chess.domain.analysis`,
    which a column could only drift from.
    """

    __tablename__ = "analysis_checkpoints"

    game_id: Mapped[str] = mapped_column(CHAR(36), ForeignKey("games.id", ondelete="CASCADE"), primary_key=True)
    ply: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), index=True)
    position_hash: Mapped[str] = mapped_column(CHAR(POSITION_HASH_LENGTH))
    # Each score is either centipawns or a mate distance, never both.
    score_before_centipawns: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score_before_mate_in: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    score_after_centipawns: Mapped[int | None] = mapped_column(Integer, nullable=True)
    score_after_mate_in: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    centipawn_loss: Mapped[int] = mapped_column(Integer)
    engine_depth: Mapped[int] = mapped_column(SmallInteger)
    engine_search_time_ms: Mapped[int] = mapped_column(Integer)
    engine_skill_level: Mapped[int] = mapped_column(SmallInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class GameReviewRow(Base):
    """Where one owner has got to while reviewing one finished game.

    The game id is the primary key, so a second review of the same game is
    impossible and a repeated start finds the cursor it left behind. The cascade
    removes the review together with the game it walks.
    """

    __tablename__ = "game_reviews"
    __table_args__ = (Index("ix_game_reviews_owner_updated", "owner_key", "updated_at", "created_at", "game_id"),)

    game_id: Mapped[str] = mapped_column(CHAR(36), ForeignKey("games.id", ondelete="CASCADE"), primary_key=True)
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), index=True)
    section: Mapped[str] = mapped_column(
        Enum("summary", "turning_point", "mistakes", "moves", name="game_review_section"),
        server_default="summary",
    )
    ply: Mapped[int] = mapped_column(Integer, server_default="0")
    page: Mapped[int] = mapped_column(Integer, server_default="0")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), index=True)


class PuzzleProfileRow(Base):
    """One durable difficulty profile per owner.

    The allowed buckets and the starting one repeat `yura_chess.domain.puzzle`;
    the repository is the only translator between the two, and a test pins them
    to each other.
    """

    __tablename__ = "puzzle_profiles"

    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), primary_key=True)
    bucket: Mapped[str] = mapped_column(
        Enum("low", "medium", "high", name="puzzle_bucket"),
        server_default="medium",
    )
    clean_streak: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    failure_streak: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    last_practice_id: Mapped[str | None] = mapped_column(String(PUZZLE_ID_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())


class PuzzleAttemptRow(Base):
    """One owner working through one catalogue puzzle.

    The puzzle id is the offline Lichess id, prefixed with YYYYMMDD: for a
    daily challenge to isolate it from free practice. Nothing here references a
    game — an attempt has its own timestamps precisely so an unfinished puzzle
    and an unfinished game can be told apart.
    """

    __tablename__ = "puzzle_attempts"
    __table_args__ = (
        Index("ix_puzzle_attempts_puzzle_status_streak", "puzzle_id", "status", "streak"),
        Index(
            "ix_puzzle_attempts_owner_status_updated",
            "owner_key",
            "status",
            "updated_at",
            "created_at",
            "puzzle_id",
        ),
    )

    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), primary_key=True)
    puzzle_id: Mapped[str] = mapped_column(
        String(PUZZLE_ID_LENGTH, collation="utf8mb4_bin"),
        primary_key=True,
    )
    # Absolute index into the puzzle's solution line, never an increment.
    node: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    mistakes: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    hints: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    ever_solved: Mapped[bool] = mapped_column(Boolean, server_default="0")
    # The clean run the owner was on when this attempt finished.
    streak: Mapped[int] = mapped_column(SmallInteger, server_default="0")
    status: Mapped[str] = mapped_column(
        Enum("active", "solved", "failed", "abandoned", name="puzzle_attempt_status"),
        server_default="active",
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    run_key: Mapped[str | None] = mapped_column(CHAR(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now(), index=True)


class RequestReplayRow(Base):
    """Idempotency record keyed by the Alice request triple."""

    __tablename__ = "request_replays"
    __table_args__ = (UniqueConstraint("skill_id", "session_id", "message_id", name="uq_request_replays_key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    skill_id: Mapped[str] = mapped_column(String(64))
    session_id: Mapped[str] = mapped_column(String(64))
    message_id: Mapped[str] = mapped_column(String(64))
    request_fingerprint: Mapped[str] = mapped_column(CHAR(FINGERPRINT_LENGTH))
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH))
    game_id: Mapped[str | None] = mapped_column(CHAR(36), ForeignKey("games.id", ondelete="CASCADE"), nullable=True)
    response_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    alice_response_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)


class UsageUserRow(Base):
    """Permanent pseudonymous user classification for aggregate reporting."""

    __tablename__ = "usage_users"
    __table_args__ = (
        Index("ix_usage_users_source_last_seen", "traffic_source", "last_seen_at"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"},
    )

    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), primary_key=True)
    traffic_source: Mapped[str] = mapped_column(Enum("real", "test", name="traffic_source"))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime)
    review_prompted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_prompt_count: Mapped[int] = mapped_column(Integer, server_default="0")
    review_prompts_disabled: Mapped[bool] = mapped_column(Boolean, server_default="0")
    daily_nudge_day: Mapped[date | None] = mapped_column(Date, nullable=True)
    daily_nudge_ignored_streak: Mapped[int] = mapped_column(SmallInteger, server_default="0")


class UsageRequestRow(Base):
    """One durable request event without raw Alice or conversation data."""

    __tablename__ = "usage_requests"
    __table_args__ = (
        Index("ix_usage_requests_created_owner", "created_at", "owner_key"),
        Index("ix_usage_requests_session_created", "session_key", "created_at"),
        Index("ix_usage_requests_owner_created", "owner_key", "created_at"),
        Index("ix_usage_requests_player_move_at", "player_move_at", "owner_key", "session_key"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"},
    )

    request_key: Mapped[str] = mapped_column(CHAR(64), primary_key=True)
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), ForeignKey("usage_users.owner_key"))
    session_key: Mapped[str] = mapped_column(CHAR(64))
    release_id: Mapped[str] = mapped_column(String(RELEASE_ID_LENGTH), default="unknown", server_default="unknown")
    command_kind: Mapped[str | None] = mapped_column(String(32))
    resolution_status: Mapped[str | None] = mapped_column(String(16))
    routing_outcome: Mapped[str | None] = mapped_column(String(24))
    review_prompt_kind: Mapped[str | None] = mapped_column(String(16))
    daily_prompt_kind: Mapped[str | None] = mapped_column(String(24))
    player_move_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class UsagePuzzlePlayRow(Base):
    __tablename__ = "usage_puzzle_plays"
    __table_args__ = (
        Index("ix_usage_puzzle_plays_created_owner", "created_at", "owner_key"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"},
    )

    run_key: Mapped[str] = mapped_column(CHAR(36), primary_key=True)
    owner_key: Mapped[str] = mapped_column(CHAR(OWNER_KEY_LENGTH), ForeignKey("usage_users.owner_key"))
    created_at: Mapped[datetime] = mapped_column(DateTime)


class UsageDashboardCacheRow(Base):
    __tablename__ = "usage_dashboard_cache"
    __table_args__ = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}

    source: Mapped[str] = mapped_column(String(8), primary_key=True)
    period: Mapped[str] = mapped_column(String(8), primary_key=True)
    reporting_day: Mapped[date] = mapped_column(Date)
    schema_version: Mapped[int] = mapped_column(Integer)
    totals: Mapped[dict[str, int]] = mapped_column(JSON)
    buckets: Mapped[dict[str, dict[str, int]]] = mapped_column(JSON)


class ReviewClickDailyRow(Base):
    __tablename__ = "review_click_daily"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    source: Mapped[str] = mapped_column(String(16), primary_key=True)
    clicks: Mapped[int] = mapped_column(BigInteger, server_default="0")


class PublishedReviewSnapshotRow(Base):
    __tablename__ = "published_review_snapshots"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    platform: Mapped[str] = mapped_column(String(16), primary_key=True)
    ratings: Mapped[int] = mapped_column(Integer)
    reviews: Mapped[int] = mapped_column(Integer)


class WebsiteReviewRow(Base):
    __tablename__ = "website_reviews"
    __table_args__ = (
        CheckConstraint("rating BETWEEN 1 AND 5", name="ck_website_reviews_rating"),
        {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rating: Mapped[int | None] = mapped_column(SmallInteger)
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
