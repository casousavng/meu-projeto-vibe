"""Database engine lifecycle and schema bootstrap."""
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import database_url

_engine: Engine | None = None

# Static DDL: contains no user input, so no parameters are required.
_SCHEMA_SQL = text(
    """
    CREATE TABLE IF NOT EXISTS products (
        id          BIGSERIAL PRIMARY KEY,
        sku         VARCHAR(64)  NOT NULL UNIQUE,
        name        VARCHAR(255) NOT NULL,
        description TEXT,
        price_cents INTEGER      NOT NULL CHECK (price_cents >= 0),
        created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
    )
    """
)


def init_schema() -> None:
    global _engine
    _engine = create_engine(
        database_url(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_recycle=1800,
        connect_args={"connect_timeout": 5},
    )
    with _engine.begin() as conn:
        conn.execute(_SCHEMA_SQL)


def get_engine() -> Engine:
    if _engine is None:
        raise RuntimeError("Database engine is not initialized")
    return _engine


def dispose_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None
