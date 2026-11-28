"""Runtime configuration loaded exclusively from environment variables.

No secret, password, or connection string is ever hardcoded. Every value that
matters for security (credentials, hostnames) must be injected at runtime by
Kubernetes (Secret -> env var). Missing required values cause a hard startup
failure rather than a silent fallback to a default password.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigurationError(RuntimeError):
    """Raised when a required environment variable is absent or malformed."""


def _required(name: str) -> str:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        raise ConfigurationError(f"Required environment variable {name!r} is not set")
    return value


def _optional_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"Environment variable {name!r} must be an integer") from exc


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    db_sslmode: str
    db_pool_min: int
    db_pool_max: int
    db_command_timeout: float


def load_settings() -> Settings:
    """Build Settings from the environment. Fails closed on missing secrets."""
    sslmode = os.environ.get("DB_SSLMODE", "require").lower()
    if sslmode not in {"require", "verify-ca", "verify-full", "prefer", "disable"}:
        raise ConfigurationError("DB_SSLMODE has an unsupported value")

    pool_min = _optional_int("DB_POOL_MIN", 1)
    pool_max = _optional_int("DB_POOL_MAX", 10)
    if pool_min < 0 or pool_max < 1 or pool_min > pool_max:
        raise ConfigurationError("Invalid DB_POOL_MIN / DB_POOL_MAX combination")

    return Settings(
        db_host=_required("DB_HOST"),
        db_port=_optional_int("DB_PORT", 5432),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        db_sslmode=sslmode,
        db_pool_min=pool_min,
        db_pool_max=pool_max,
        db_command_timeout=float(os.environ.get("DB_COMMAND_TIMEOUT", "10")),
    )
