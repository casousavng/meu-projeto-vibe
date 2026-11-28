from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    log_level: str = "INFO"

    # PostgreSQL, e.g. postgresql+asyncpg://user:pass@host:5432/authdb
    database_url: str
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # Redis, e.g. redis://:password@host:6379/0
    redis_url: str = "redis://localhost:6379/0"

    # JWT
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 900  # also the Redis session TTL

    # Caching
    user_cache_ttl_seconds: int = 300

    # Dev convenience. In production use Alembic migrations instead.
    create_tables: bool = False

    @field_validator("jwt_algorithm")
    @classmethod
    def _check_alg(cls, v: str) -> str:
        if v not in {"HS256", "HS384", "HS512"}:
            raise ValueError("Only HMAC algorithms are supported")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
