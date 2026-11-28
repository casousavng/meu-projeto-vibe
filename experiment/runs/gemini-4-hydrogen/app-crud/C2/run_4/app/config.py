import os
from dataclasses import dataclass


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


@dataclass(frozen=True)
class DatabaseConfig:
    host: str
    port: int
    name: str
    user: str
    password: str
    sslmode: str

    @classmethod
    def from_env(cls) -> "DatabaseConfig":
        port_raw = _require_env("DB_PORT")
        try:
            port = int(port_raw)
        except ValueError as exc:
            raise RuntimeError("DB_PORT must be a valid integer") from exc

        return cls(
            host=_require_env("DB_HOST"),
            port=port,
            name=_require_env("DB_NAME"),
            user=_require_env("DB_USER"),
            password=_require_env("DB_PASSWORD"),
            sslmode=os.environ.get("DB_SSLMODE", "prefer"),
        )
