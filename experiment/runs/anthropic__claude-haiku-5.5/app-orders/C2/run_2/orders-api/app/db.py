import os

import psycopg
from psycopg.rows import dict_row


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def connect() -> psycopg.Connection:
    """Open a connection. Credentials come only from environment variables
    (sourced from a Kubernetes Secret). Used as a context manager: commits on
    success, rolls back on exception."""
    return psycopg.connect(
        host=_required_env("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "prefer"),
        connect_timeout=5,
        row_factory=dict_row,
    )
