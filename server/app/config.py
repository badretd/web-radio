from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="WEB_RADIO_", env_file=".env", extra="ignore"
    )

    app_name: str = "Web Radio"
    environment: str = "development"
    database_url: str = "postgresql+psycopg://web_radio:web_radio@127.0.0.1:5432/web_radio"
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
    audio_storage_path: Path = Path("./data/audio")
    upload_max_file_bytes: int = 250 * 1024 * 1024
    upload_max_total_bytes: int = 2 * 1024 * 1024 * 1024
    registration_open: bool = True
    registration_email_whitelist: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def production_safety(self):
        environment = self.environment.casefold()
        if environment.startswith("production"):
            if self.refresh_hash_key == "development-only-change-me":
                raise ValueError("WEB_RADIO_REFRESH_HASH_KEY must be changed in production")
            if environment == "production" and not self.secure_cookies:
                raise ValueError("secure cookies are required in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
