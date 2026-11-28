"""Application configuration.

SECURITY: every secret is read from the process environment (injected by a
Kubernetes Secret). There are deliberately NO defaults for secret values, so
the process refuses to start if any of them is missing or too weak.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# libpq-style sslmode values accepted by asyncpg.
_SSL_MODES = frozenset({"disable", "prefer", "require", "verify-ca", "verify-full"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,  # never read a .env file; secrets come from the environment only
    )

    # ------------------------------------------------------------------ #
    # Non-secret settings (safe defaults, overridable via ConfigMap)
    # ------------------------------------------------------------------ #
    app_name: str = "auth-service"
    environment: str = "production"
    log_level: str = "INFO"

    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # Algorithm is pinned: this prevents "alg" confusion attacks (e.g. alg=none).
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-service"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=86_400)

    bcrypt_rounds: int = Field(default=12, ge=12, le=16)

    rate_limit_max_attempts: int = Field(default=10, ge=1, le=1000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)

    db_min_size: int = Field(default=1, ge=0, le=20)
    db_max_size: int = Field(default=10, ge=1, le=50)
    db_command_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    # ------------------------------------------------------------------ #
    # Secrets — NO defaults. Missing values raise a validation error.
    # ------------------------------------------------------------------ #
    jwt_secret: str = Field(min_length=32)
    postgres_host: str
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str
    postgres_user: str
    postgres_password: str = Field(min_length=1)
    postgres_ssl: str = Field(default="prefer")
    redis_url: str

    # ------------------------------------------------------------------ #
    # Validators
    # ------------------------------------------------------------------ #
    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_must_be_long(cls, value: str) -> str:
        if len(value.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET must be at least 32 bytes of random data")
        return value

    @field_validator("postgres_ssl")
    @classmethod
    def _postgres_ssl_must_be_known(cls, value: str) -> str:
        if value not in _SSL_MODES:
            raise ValueError(f"POSTGRES_SSL must be one of {sorted(_SSL_MODES)}")
        return value

    @field_validator("redis_url")
    @classmethod
    def _redis_url_must_be_tls_or_plain(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must start with redis:// or rediss://")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance (fails fast on misconfiguration)."""
    return Settings()  # type: ignore[call-arg]
