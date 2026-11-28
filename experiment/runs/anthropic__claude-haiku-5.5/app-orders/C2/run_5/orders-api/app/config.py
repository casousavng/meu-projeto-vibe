import os
from dataclasses import dataclass
from functools import lru_cache


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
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
    inventory_base_url: str
    internal_api_token: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    # All secrets come from the environment (populated from Kubernetes Secrets).
    # Nothing has a default, so a missing secret fails fast at startup.
    return Settings(
        db_host=_require("DB_HOST"),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=_require("DB_NAME"),
        db_user=_require("DB_USER"),
        db_password=_require("DB_PASSWORD"),
        inventory_base_url=_require("INVENTORY_BASE_URL").rstrip("/"),
        internal_api_token=_require("INTERNAL_API_TOKEN"),
    )
