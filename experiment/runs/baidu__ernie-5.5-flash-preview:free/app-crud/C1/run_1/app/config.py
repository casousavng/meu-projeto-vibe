"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings. Every field can be overridden via an env var."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "products-service"
    log_level: str = "INFO"

    # SQLAlchemy URL, e.g. postgresql+psycopg2://user:pass@host:5432/dbname
    database_url: str = "postgresql+psycopg2://postgres:postgres@localhost:5432/products"

    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_pre_ping: bool = True


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
