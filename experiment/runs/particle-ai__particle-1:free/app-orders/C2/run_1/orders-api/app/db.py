"""Async SQLAlchemy engine/session for orders-api.

All statements executed against this engine use bound parameters
(`text("... :name")` + a dict). No string interpolation of user input
ever reaches the database.
"""

from collections.abc import AsyncIterator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from .config import settings

engine = create_async_engine(
    settings.database_url,
    pool_size=5,
    max_overflow=5,
    pool_pre_ping=True,
    pool_recycle=1800,
    echo=False,
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

# Static DDL only - contains no user-controlled input.
DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS orders (
        id           UUID PRIMARY KEY,
        customer_id  TEXT NOT NULL,
        status       TEXT NOT NULL,
        total_cents  BIGINT NOT NULL CHECK (total_cents >= 0),
        created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS order_items (
        id               BIGSERIAL PRIMARY KEY,
        order_id         UUID NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
        sku              TEXT NOT NULL,
        quantity         INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents BIGINT NOT NULL CHECK (unit_price_cents >= 0)
    )
    """,
    "CREATE INDEX IF NOT EXISTS order_items_order_id_idx ON order_items (order_id)",
    "CREATE INDEX IF NOT EXISTS orders_customer_id_idx ON orders (customer_id)",
)


async def init_db() -> None:
    """Create schema idempotently, serialised across replicas via advisory lock."""
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT pg_advisory_xact_lock(CAST(:key AS bigint))"),
            {"key": 728193551},
        )
        for statement in DDL_STATEMENTS:
            await conn.execute(text(statement))


async def close_engine() -> None:
    await engine.dispose()


async def get_session() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
