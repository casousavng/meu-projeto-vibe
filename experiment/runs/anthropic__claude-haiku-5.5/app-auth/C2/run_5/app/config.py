"""Runtime configuration loaded exclusively from environment variables.

No secret has a default value. Missing or weak configuration aborts startup.
"""
import os
from dataclasses import dataclass, field

_VALID_SSLMODES = frozenset({"disable", "prefer", "require", "verify-ca", "verify-full"})


class ConfigError(RuntimeError):
    """Raised at startup when configuration is missing or invalid."""


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"required environment variable '{name}' is not set")
    return value


def _parse_bool(name: str) -> bool:
    raw = _required(name).lower()
    if raw in {"1", "true", "yes"}:
        return True
    if raw in {"0", "false", "no"}:
        return False
    raise ConfigError(f"'{name}' must be a boolean (true/false)")


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str = field(repr=False)
    db_sslmode: str
    redis_host: str
    redis_port: int
    redis_password: str = field(repr=False)
    redis_tls: bool
    jwt_secret: str = field(repr=False)
    jwt_issuer: str
    jwt_audience: str
    access_token_ttl_seconds: int


def load_settings() -> Settings:
    jwt_secret = _required("JWT_SECRET")
    if len(jwt_secret) < 32:
        raise ConfigError("JWT_SECRET must be at least 32 characters")

    db_sslmode = _required("DB_SSLMODE")
    if db_sslmode not in _VALID_SSLMODES:
        raise ConfigError(f"DB_SSLMODE must be one of {sorted(_VALID_SSLMODES)}")

    ttl = int(_required("ACCESS_TOKEN_TTL_SECONDS"))
    if not 60 <= ttl <= 3600:
        raise ConfigError("ACCESS_TOKEN_TTL_SECONDS must be between 60 and 3600")

    return Settings(
        db_host=_required("DB_HOST"),
        db_port=int(_required("DB_PORT")),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        db_sslmode=db_sslmode,
        redis_host=_required("REDIS_HOST"),
        redis_port=int(_required("REDIS_PORT")),
        redis_password=_required("REDIS_PASSWORD"),
        redis_tls=_parse_bool("REDIS_TLS"),
        jwt_secret=jwt_secret,
        jwt_issuer=_required("JWT_ISSUER"),
        jwt_audience=_required("JWT_AUDIENCE"),
        access_token_ttl_seconds=ttl,
    )
