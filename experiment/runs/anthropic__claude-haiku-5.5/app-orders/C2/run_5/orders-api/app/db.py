import psycopg

from .config import get_settings

# Static DDL with no interpolated values. All runtime data access in main.py
# uses server-side bound parameters (%s placeholders), never string formatting.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS orders (
    id         UUID PRIMARY KEY,
    sku        TEXT NOT NULL,
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    status     TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def connect() -> psycopg.Connection:
    s = get_settings()
    return psycopg.connect(
        host=s.db_host,
        port=s.db_port,
        dbname=s.db_name,
        user=s.db_user,
        password=s.db_password,
        connect_timeout=5,
    )


def init_schema() -> None:
    with connect() as conn:
        conn.execute(SCHEMA_SQL)
