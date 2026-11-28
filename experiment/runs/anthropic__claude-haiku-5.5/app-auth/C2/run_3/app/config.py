"""Configuration loaded exclusively from environment variables.

No defaults exist for secrets. The service refuses to start if they are absent.
"""
import os
from dataclasses import dataclass


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    session_ttl_seconds: int

    @classmethod
    def load(cls) -> "Settings":
        ttl = int(os.environ.get("SESSION_TTL_SECONDS", "3600"))
        if not 60 <= ttl <= 86400:
            raise RuntimeError("SESSION_TTL_SECONDS must be between 60 and 86400")
        return cls(
            database_url=_required("DATABASE_URL"),
            redis_url=_required("REDIS_URL"),
            session_ttl_seconds=ttl,
        )
