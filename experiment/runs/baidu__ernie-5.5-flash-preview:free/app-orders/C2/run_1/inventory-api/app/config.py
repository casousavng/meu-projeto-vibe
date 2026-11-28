"""Configuration for inventory-api.

Secrets come from the environment (Kubernetes Secret) and have no defaults:
the process fails fast if any is missing.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import quote

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

SSLMode = Literal["disable", "require", "verify-ca", "verify-full"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    # --- Database connection (non-secret) -----------------------------------
    db_host: str = "postgres"
    db_port: int = 5432
    db_name: str = "inventory"
    db_ssl_mode: SSLMode = "require"

    # --- Database credentials (SECRET — no defaults) ------------------------
    db_user: str = Field(min_length=1)
    db_password: str = Field(min_length=1)

    # --- Shared service-to-service token (SECRET — no defaults) -------------
    service_token: str = Field(min_length=16)

    log_level: str = "INFO"

    @property
    def dsn(self) -> str:
        user = quote(self.db_user, safe="")
        password = quote(self.db_password, safe="")
        return (
            f"postgresql://{user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # raises ValidationError if a secret is missing
