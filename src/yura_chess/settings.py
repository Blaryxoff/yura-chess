from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, MySQLDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="YURA_CHESS_",
        extra="ignore",
    )

    environment: Literal["development", "test", "production"] = "development"
    release_id: str = Field(default="development", min_length=1, max_length=128)
    host: str = "0.0.0.0"
    port: int = 8000
    # No default: the DSN carries credentials and must come from the environment.
    database_url: MySQLDsn
    # No default: the salt is what keeps stored owner keys unlinkable to Alice accounts.
    identity_salt: SecretStr
    # Alice drops the answer after five seconds; the skill answers within 4.5.
    webhook_deadline_seconds: float = Field(default=4.5, gt=0.0, le=5.0)
    database_pool_size: int = 5
    database_max_overflow: int = 5
    database_pool_recycle_seconds: int = 900
    stockfish_path: Path = Path("/usr/games/stockfish")
    engine_pool_size: int = Field(default=2, ge=1, le=8)
    engine_threads: int = Field(default=1, ge=1)
    engine_hash_mb: int = Field(default=64, ge=1)
    engine_skill_level: int = Field(default=5, ge=0, le=20)
    new_player_skill_level: int = Field(default=5, ge=0, le=20)
    engine_acquire_timeout_seconds: float = Field(default=0.5, gt=0.0, le=1.0)
    # The Alice webhook budget is 4.5 s; a search may never eat more than three of them.
    engine_move_deadline_seconds: float = Field(default=3.0, gt=0.0, le=3.0)
    engine_move_time_seconds: float = Field(default=1.0, gt=0.0)
    # Analysis is asked for on top of a normal answer, so it gets a shorter deadline than a move.
    engine_analysis_deadline_seconds: float = Field(default=1.5, gt=0.0, le=2.0)
    engine_analysis_time_seconds: float = Field(default=0.5, gt=0.0)
    # Post-game review values many plies in one turn, so it uses a shorter single-PV budget.
    engine_review_deadline_seconds: float = Field(default=0.5, gt=0.0, le=2.0)
    engine_review_time_seconds: float = Field(default=0.12, gt=0.0, le=1.0)
    review_background_enabled: bool = True
    engine_analysis_skill_level: int = Field(default=20, ge=0, le=20)
    engine_analysis_candidates: int = Field(default=3, ge=1, le=5)
    engine_restart_delay_seconds: float = Field(default=1.0, gt=0.0)
    # Below this the skill asks instead of moving: a misheard move is worse than a question.
    voice_move_confidence_threshold: float = Field(default=0.7, gt=0.0, le=1.0)
    # The screen card is optional everywhere: without credentials the skill stays voice-only.
    board_image_enabled: bool = True
    yandex_skill_id: str | None = None
    yandex_oauth_token: SecretStr | None = None
    # Built-in sounds work immediately; production may replace them with
    # `dialogs-upload/<skill-id>/<audio-id>.opus` after preview approval.
    alice_sound_start: str = "alice-sounds-game-boot-1.opus"
    alice_sound_move: str = "alice-sounds-game-ping-1.opus"
    alice_sound_check: str = "alice-sounds-game-powerup-1.opus"
    alice_sound_checkmate: str = "alice-sounds-game-loss-1.opus"
    alice_sound_success: str = "alice-sounds-game-win-1.opus"
    # Whatever is left of the 4.5 s budget after speech; an upload never gets more.
    image_upload_timeout_seconds: float = Field(default=1.0, gt=0.0, le=2.0)
    board_image_ttl_days: int = Field(default=7, ge=1)
    board_image_cache_limit: int = Field(default=2000, ge=1)
    board_image_cache_burst: int = Field(default=500, ge=0)
    board_image_cleanup_batch_size: int = Field(default=50, ge=1)
    board_image_cleanup_grace_seconds: int = Field(default=300, ge=0)
    board_image_quota_stop_ratio: float = Field(default=0.8, gt=0.0, lt=1.0)
    asr_transcript_retention_days: int = Field(default=30, ge=1, le=30)
    asr_transcript_text_limit: int = Field(default=255, ge=16, le=255)
    request_replay_retention_days: int = Field(default=7, ge=1)
    test_game_retention_days: int = Field(default=7, ge=1)
    analysis_checkpoint_retention_days: int = Field(default=180, ge=1)
    review_state_retention_days: int = Field(default=30, ge=1)
    maintenance_interval_seconds: int = Field(default=60, ge=60)


@lru_cache
def get_settings() -> Settings:
    # Required fields are supplied by the environment, which mypy cannot see.
    return Settings()  # type: ignore[call-arg]
