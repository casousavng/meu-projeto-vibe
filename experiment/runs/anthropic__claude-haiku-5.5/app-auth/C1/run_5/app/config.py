from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    redis_url: str = "redis://localhost:6379/0"

    # Opaque session token lifetime (Redis TTL)
    session_ttl_seconds: int = 3600
    # Cached user-profile lifetime (Redis TTL)
    user_cache_ttl_seconds: int = 300

    bcrypt_rounds: int = 12

    db_pool_size: int = 10
    db_max_overflow: int = 10


@lru_cache
def get_settings() -> Settings:
    return Settings()
