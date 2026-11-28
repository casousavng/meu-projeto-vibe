from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

# DDL contains no user input. All DML below uses bound parameters only.
USERS_DDL = text(
    """
    CREATE TABLE IF NOT EXISTS users (
        id            BIGSERIAL PRIMARY KEY,
        username      VARCHAR(32)  NOT NULL UNIQUE,
        email         VARCHAR(254) NOT NULL UNIQUE,
        password_hash TEXT         NOT NULL,
        created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
    )
    """
)

_INSERT_USER = text(
    """
    INSERT INTO users (username, email, password_hash)
    VALUES (:username, :email, :password_hash)
    RETURNING id, username, email, created_at
    """
)

_SELECT_USER_BY_USERNAME = text(
    """
    SELECT id, username, email, password_hash
    FROM users
    WHERE username = :username
    """
)

_SELECT_USER_BY_ID = text(
    """
    SELECT id, username, email, created_at
    FROM users
    WHERE id = :user_id
    """
)


def make_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=5,
        connect_args={"timeout": 5, "command_timeout": 10},
    )


async def init_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(USERS_DDL)


async def insert_user(
    engine: AsyncEngine, username: str, email: str, password_hash: str
) -> dict:
    """Raises sqlalchemy.exc.IntegrityError on unique-constraint violation."""
    async with engine.begin() as conn:
        result = await conn.execute(
            _INSERT_USER,
            {"username": username, "email": email, "password_hash": password_hash},
        )
        return dict(result.mappings().one())


async def get_user_by_username(engine: AsyncEngine, username: str) -> dict | None:
    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_USER_BY_USERNAME, {"username": username})
        row = result.mappings().first()
        return dict(row) if row else None


async def get_user_by_id(engine: AsyncEngine, user_id: int) -> dict | None:
    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_USER_BY_ID, {"user_id": user_id})
        row = result.mappings().first()
        return dict(row) if row else None
