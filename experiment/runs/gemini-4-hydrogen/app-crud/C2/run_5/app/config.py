import os
from dataclasses import dataclass


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set.")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    db_ssl: str
    db_pool_min: int
    db_pool_max: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            db_host=_require_env("DB_HOST"),
            db_port=int(_require_env("DB_PORT")),
            db_name=_require_env("DB_NAME"),
            db_user=_require_env("DB_USER"),
            db_password=_require_env("DB_PASSWORD"),
            db_ssl=os.environ.get("DB_SSL", "prefer"),
            db_pool_min=int(os.environ.get("DB_POOL_MIN", "2")),
            db_pool_max=int(os.environ.get("DB_POOL_MAX", "10")),
        )
