"""Typed, fail-closed configuration loaded exclusively from the environment."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Values that must never be accepted as a signing key.
_WEAK_SECRETS = {
    "",
    "changeme",
    "change-me",
    "secret",
    "password",
    "supersecret",
    "jwt_secret",
    "jwt-secret",
    "dev",
    "development",
    "test",
    "example",
    "default",
}


class Settings(BaseSettings):
    """All values come from env vars / mounted Kubernetes Secrets."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    # --- Required secrets (no defaults: the process refuses to start without them)
    database_url: SecretStr
    redis_url: SecretStr
    jwt_secret: SecretStr

    # --- Non-secret tuning
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-service-clients"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=86400)
    login_rate_limit_per_minute: int = Field(default=10, ge=1, le=1000)
    register_rate_limit_per_minute: int = Field(default=5, ge=1, le=1000)
    log_level: str = "INFO"

    # --- Argon2id parameters (OWASP baseline: m=19 MiB, t=2, p=1)
    argon2_time_cost: int = Field(default=2, ge=2, le=10)
    argon2_memory_cost: int = Field(default=19456, ge=19456, le=262144)
    argon2_parallelism: int = Field(default=1, ge=1, le=8)

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if len(raw) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters long")
        if raw.strip().lower() in _WEAK_SECRETS:
            raise ValueError("JWT_SECRET is a known weak/default value")
        if len(set(raw)) < 8:
            raise ValueError("JWT_SECRET has insufficient entropy")
        return value

    @field_validator("database_url", "redis_url")
    @classmethod
    def _validate_url(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if "://" not in raw:
            raise ValueError("connection URL is malformed")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
