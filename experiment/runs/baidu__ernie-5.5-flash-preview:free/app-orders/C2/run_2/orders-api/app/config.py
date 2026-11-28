"""Environment-driven configuration. No defaults for secrets."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,  # never read a .env file inside the container
    )

    # Injected from a Kubernetes Secret -> environment variable.
    database_url: str = Field(..., min_length=10)
    internal_api_token: str = Field(..., min_length=16)

    # Non-sensitive, injected from a ConfigMap.
    inventory_api_url: str = Field(...)
    http_timeout_seconds: float = Field(2.0, gt=0.0, le=30.0)
    db_pool_min_size: int = Field(1, ge=0, le=20)
    db_pool_max_size: int = Field(10, ge=1, le=50)
    log_level: str = Field("INFO")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Fail fast at startup if any required environment variable is missing."""
    return Settings()  # type: ignore[call-arg]
