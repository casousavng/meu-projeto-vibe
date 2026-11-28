"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "auth-service"
    environment: str = "development"
    debug: bool = False

    # PostgreSQL
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # Redis
    redis_url: str = "redis://localhost:6379/0"
    redis_max_connections: int = 50

    # JWT / sessions
    jwt_secret: str = "insecure-development-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 900  # 15 minutes

    # Password hashing
    bcrypt_rounds: int = 12

    # Login throttling
    login_max_attempts: int = 10
    login_attempt_window_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
