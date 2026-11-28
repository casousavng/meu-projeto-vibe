"""Configuration loaded exclusively from environment variables.

No secret has a default value: if a required variable is missing the process
fails fast at startup instead of silently falling back to a weak default.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=False,
        env_file=None,  # never read a .env file in the container
    )

    # --- required, no defaults -------------------------------------------
    database_url: SecretStr = Field(..., min_length=1)
    internal_api_token: SecretStr = Field(..., min_length=32)
    inventory_api_url: str = Field(..., min_length=1)

    # --- tunables ---------------------------------------------------------
    db_pool_min_size: int = Field(default=2, ge=1, le=50)
    db_pool_max_size: int = Field(default=10, ge=1, le=100)
    inventory_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    @field_validator("inventory_api_url")
    @classmethod
    def _validate_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("INVENTORY_API_URL must be an http(s) URL")
        return value.rstrip("/")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
