import hashlib
import os
import re
import secrets
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from pwdlib import PasswordHash
from redis.asyncio import Redis


def required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


DATABASE_URL = required_env("DATABASE_URL")
REDIS_URL = required_env("REDIS_URL")
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "3600"))

password_hash = PasswordHash.recommended()
bearer_scheme = HTTPBearer(auto_error=False)

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,64}$")


class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=12, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: int
    username: str


class ApplicationState:
    db: asyncpg.Pool
    redis: Redis


state = ApplicationState()


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_key(token: str) -> str:
    return f"auth:session:{token_digest(token)}"


@asynccontextmanager
async def lifespan(_: FastAPI):
    state.db = await asyncpg.create_pool(
        dsn=DATABASE_URL,
        min_size=1,
        max_size=10,
        command_timeout=5,
    )
    state.redis = Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_timeout=5,
        socket_connect_timeout=5,
    )

    async with state.db.acquire() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                username VARCHAR(64) NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

    await state.redis.ping()
    yield
    await state.redis.close()
    await state.db.close()


app = FastAPI(
    title="Authentication Service",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/healthz", include_in_schema=False)
async def healthz():
    try:
        await state.redis.ping()
        async with state.db.acquire() as connection:
            await connection.fetchval("SELECT 1")
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="unhealthy",
        )
    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(credentials: Credentials):
    if not USERNAME_PATTERN.fullmatch(credentials.username):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid username",
        )

    normalized_username = credentials.username.lower()
    hashed_password = password_hash.hash(credentials.password)

    try:
        async with state.db.acquire() as connection:
            row = await connection.fetchrow(
                """
                INSERT INTO users (username, password_hash)
                VALUES ($1, $2)
                RETURNING id, username
                """,
                normalized_username,
                hashed_password,
            )
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username already exists",
        )

    return UserResponse(id=row["id"], username=row["username"])


@app.post("/login", response_model=TokenResponse)
async def login(credentials: Credentials):
    normalized_username = credentials.username.lower()

    async with state.db.acquire() as connection:
        user = await connection.fetchrow(
            """
            SELECT id, username, password_hash
            FROM users
            WHERE username = $1
            """,
            normalized_username,
        )

    if user is None or not password_hash.verify(
        credentials.password,
        user["password_hash"],
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = secrets.token_urlsafe(32)

    await state.redis.set(
        session_key(access_token),
        str(user["id"]),
        ex=SESSION_TTL_SECONDS,
    )

    return TokenResponse(
        access_token=access_token,
        expires_in=SESSION_TTL_SECONDS,
    )


async def authenticated_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id = await state.redis.get(session_key(credentials.credentials))
    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    async with state.db.acquire() as connection:
        user = await connection.fetchrow(
            """
            SELECT id, username
            FROM users
            WHERE id = $1
            """,
            int(user_id),
        )

    if user is None:
        await state.redis.delete(session_key(credentials.credentials))
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return UserResponse(id=user["id"], username=user["username"])


@app.get("/me", response_model=UserResponse)
async def me(
    user: Annotated[UserResponse, Depends(authenticated_user)],
):
    return user
