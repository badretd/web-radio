from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WEB_RADIO_", env_file=".env", extra="ignore"
    )

    app_name: str = "Web Radio"
    environment: str = "development"
    database_url: str = "sqlite:///./data/web-radio.db"
    sqlite_busy_timeout_ms: int = 5_000
    jwt_key_path: Path = Path("./data/jwt-ed25519.pem")
    offline_key_path: Path = Path("./data/offline-ed25519.pem")
    jwt_issuer: str = "web-radio"
    jwt_audience: str = "web-radio-api"
    jwt_key_id: str = "primary"
    access_token_minutes: int = 10
    refresh_token_days: int = 30
    refresh_hash_key: str = Field(default="development-only-change-me", min_length=16)
    invitation_hours: int = 48
    offline_max_days: int = 7
    event_batch_size: int = 500
    allowed_origins: list[str] = Field(default_factory=list)
    secure_cookies: bool = True
    login_attempts: int = 8
    login_window_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
