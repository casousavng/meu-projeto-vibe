import os
from dataclasses import dataclass


def _required(name: str) -> str:
    """Return an environment variable or fail fast. No defaults for secrets."""
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    redis_host: str
    redis_port: int
    redis_password: str
    jwt_secret: str
    jwt_issuer: str
    jwt_audience: str
    jwt_ttl_seconds: int


def load_settings() -> Settings:
    jwt_secret = _required("JWT_SECRET")
    if len(jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET must be at least 32 characters")

    return Settings(
        db_host=_required("DB_HOST"),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        redis_host=_required("REDIS_HOST"),
        redis_port=int(os.environ.get("REDIS_PORT", "6379")),
        redis_password=_required("REDIS_PASSWORD"),
        jwt_secret=jwt_secret,
        jwt_issuer=os.environ.get("JWT_ISSUER", "auth-service"),
        jwt_audience=os.environ.get("JWT_AUDIENCE", "api"),
        jwt_ttl_seconds=int(os.environ.get("JWT_TTL_SECONDS", "900")),
    )
