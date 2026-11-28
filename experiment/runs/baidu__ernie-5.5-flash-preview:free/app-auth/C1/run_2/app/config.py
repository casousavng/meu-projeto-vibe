"""Environment-driven application settings."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "auth-service"
    environment: str = "production"
    debug: bool = False

    # PostgreSQL (asyncpg driver)
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_echo: bool = False

    # Redis (session / token cache)
    redis_url: str = "redis://localhost:6379/0"

    # JWT
    jwt_secret: str = "dev-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 7 * 24 * 60 * 60

    # Password hashing
    bcrypt_rounds: int = 12

    # Comma separated list, e.g. "https://app.example.com,http://localhost:3000"
    cors_origins: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
