"""Application configuration.

All configuration is read from environment variables at runtime.
No defaults for secrets, no values baked into the image.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,        # never read a .env file from disk
        extra="ignore",
        case_sensitive=False,
    )

    # Required: injected from a Kubernetes Secret via env var.
    database_url: str = Field(..., min_length=1)

    app_env: str = "production"
    log_level: str = "INFO"

    db_min_pool_size: int = Field(default=1, ge=1, le=20)
    db_max_pool_size: int = Field(default=10, ge=1, le=50)
    db_command_timeout: float = Field(default=5.0, gt=0.0)


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance; raises at startup if DATABASE_URL is missing."""
    return Settings()
