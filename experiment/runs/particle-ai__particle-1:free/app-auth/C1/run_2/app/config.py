from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, sourced from env vars (12-factor)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_name: str = "auth-service"
    environment: str = "dev"
    debug: bool = False

    # Infrastructure
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    redis_url: str = "redis://localhost:6379/0"

    # JWT / sessions
    jwt_secret: str = "dev-only-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 3600

    # Password hashing
    bcrypt_rounds: int = 12

    # CORS
    cors_origins: list[str] = ["*"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
