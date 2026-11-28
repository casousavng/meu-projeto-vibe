"""Application configuration.

Every setting is read from the process environment.  There are deliberately
NO defaults for secrets: if a required value is absent the process raises at
import time instead of silently falling back to an insecure default.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed, validated view of the environment."""

    model_config = SettingsConfigDict(
        env_file=None,        # never read a .env file in production
        extra="ignore",
        case_sensitive=False,
    )

    # --- Database -----------------------------------------------------------
    # No defaults: these MUST be injected by the environment / K8s Secret.
    pg_host: str
    pg_port: int = 5432
    pg_db: str
    pg_user: str
    pg_password: str = Field(min_length=16)

    # --- Connection pool ----------------------------------------------------
    pg_pool_min_size: int = Field(default=1, ge=0, le=50)
    pg_pool_max_size: int = Field(default=10, ge=1, le=50)

    # --- Runtime ------------------------------------------------------------
    app_env: str = "production"
    log_level: str = "INFO"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton (validated once)."""
    return Settings()  # type: ignore[call-arg]
