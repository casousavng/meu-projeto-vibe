"""PostgreSQL data access layer.

Every statement in this module is a **parameterised** query.  Untrusted input
is only ever bound through ``$1`` / ``$2`` placeholders and never concatenated
or interpolated into SQL text.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

import asyncpg

from .config import Settings

# --------------------------------------------------------------------- queries
Q_INSERT_USER = """
    INSERT INTO auth.users (email, password_hash)
    VALUES ($1, $2)
    ON CONFLICT (email) DO NOTHING
    RETURNING id, email, password_hash, disabled, created_at, updated_at
"""

Q_SELECT_USER_BY_EMAIL = """
    SELECT id, email, password_hash, disabled, created_at, updated_at
    FROM auth.users
    WHERE email = $1
"""

Q_SELECT_USER_BY_ID = """
    SELECT id, email, password_hash, disabled, created_at, updated_at
    FROM auth.users
    WHERE id = $1 AND disabled = FALSE
"""

Q_UPDATE_PASSWORD_HASH = """
    UPDATE auth.users
    SET password_hash = $2
    WHERE id = $1
"""

Q_PING = "SELECT 1"


# ----------------------------------------------------------------------- model
@dataclass(frozen=True, slots=True)
class UserRow:
    id: uuid.UUID
    email: str
    password_hash: str
    disabled: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: asyncpg.Record) -> "UserRow":
        return cls(
            id=record["id"],
            email=record["email"],
            password_hash=record["password_hash"],
            disabled=record["disabled"],
            created_at=record["created_at"],
            updated_at=record["updated_at"],
        )


# ----------------------------------------------------------------------- pool
async def create_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        dsn=settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        max_inactive_connection_lifetime=300,
        max_queries=50_000,
        command_timeout=10,
        statement_cache_size=200,
        server_settings={
            "application_name": "auth-service",
            "search_path": "auth, public",
        },
    )


# -------------------------------------------------------------------- queries
async def insert_user(
    conn: asyncpg.Connection, email: str, password_hash: str
) -> UserRow | None:
    """Insert a user.  Returns ``None`` when the e-mail is already taken."""
    record = await conn.fetchrow(Q_INSERT_USER, email, password_hash)
    return UserRow.from_record(record) if record is not None else None


async def fetch_user_by_email(conn: asyncpg.Connection, email: str) -> UserRow | None:
    record = await conn.fetchrow(Q_SELECT_USER_BY_EMAIL, email)
    return UserRow.from_record(record) if record is not None else None


async def fetch_user_by_id(conn: asyncpg.Connection, user_id: uuid.UUID) -> UserRow | None:
    record = await conn.fetchrow(Q_SELECT_USER_BY_ID, user_id)
    return UserRow.from_record(record) if record is not None else None


async def update_password_hash(
    conn: asyncpg.Connection, user_id: uuid.UUID, password_hash: str
) -> None:
    await conn.execute(Q_UPDATE_PASSWORD_HASH, user_id, password_hash)


async def ping(conn: asyncpg.Connection) -> int:
    return await conn.fetchval(Q_PING)
