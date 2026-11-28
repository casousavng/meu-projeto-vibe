"""Runtime configuration. Every value comes from the environment; nothing has a default secret."""
import os
from dataclasses import dataclass

from psycopg.conninfo import make_conninfo


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_dsn: str
    inventory_base_url: str
    inventory_api_token: str
    inventory_timeout_seconds: float


def load_settings() -> Settings:
    # make_conninfo quotes/escapes each keyword value, so special characters
    # in the password cannot break or inject into the connection string.
    db_dsn = make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
    )
    return Settings(
        db_dsn=db_dsn,
        inventory_base_url=_required_env("INVENTORY_BASE_URL"),
        inventory_api_token=_required_env("INVENTORY_API_TOKEN"),
        inventory_timeout_seconds=float(os.environ.get("INVENTORY_TIMEOUT_SECONDS", "3")),
    )
