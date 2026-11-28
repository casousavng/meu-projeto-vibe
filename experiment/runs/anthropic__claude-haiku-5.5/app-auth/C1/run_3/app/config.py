from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    log_level: str = "INFO"

    database_url: str  # postgresql+asyncpg://user:pass@host:5432/db
    redis_url: str     # redis://host:6379/0

    jwt_secret: str    # required; no insecure default
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "auth-service"
    access_token_ttl_seconds: int = 900
    user_cache_ttl_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
