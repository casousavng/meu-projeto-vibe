"""Environment-driven configuration (12-factor style)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- application ---
    app_name: str = "auth-service"
    environment: str = Field(default="production")
    debug: bool = False
    log_level: str = "INFO"

    # --- PostgreSQL ---
    database_url: str = "postgresql+asyncpg://auth:auth@127.0.0.1:5432/auth"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_pool_recycle: int = 1800
    db_echo: bool = False
    # Convenience for local/demo clusters; production should run migrations instead.
    auto_create_tables: bool = True

    # --- Redis ---
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_max_connections: int = Field(default=50, ge=1, le=500)

    # --- auth / tokens ---
    jwt_secret: str = "dev-insecure-secret-change-me-please"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = Field(default=900, ge=60)          # 15 min
    refresh_token_ttl_seconds: int = Field(default=1_209_600, ge=300)  # 14 days
    bcrypt_rounds: int = Field(default=12, ge=4, le=16)

    @field_validator("jwt_secret")
    @classmethod
    def _secret_must_be_long(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("jwt_secret must be at least 32 characters long")
        return value

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"prod", "production"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
