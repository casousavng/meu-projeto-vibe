"""Application settings, loaded from environment variables."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Async SQLAlchemy DSN. Plain "postgresql://" / "postgres://" URLs are
    # rewritten to the asyncpg driver automatically.
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/products"

    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_echo: bool = False

    @field_validator("database_url")
    @classmethod
    def _normalize_dsn(cls, value: str) -> str:
        for prefix in ("postgresql://", "postgres://"):
            if value.startswith(prefix):
                return "postgresql+asyncpg://" + value[len(prefix):]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
