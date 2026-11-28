import psycopg

from .config import get_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stock (
    sku      TEXT PRIMARY KEY,
    quantity INTEGER NOT NULL CHECK (quantity >= 0)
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
