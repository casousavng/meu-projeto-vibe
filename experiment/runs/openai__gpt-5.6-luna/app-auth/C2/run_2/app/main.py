import hashlib
import os
import secrets
from contextlib import asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, EmailStr, Field
from pwdlib import PasswordHash
from redis.asyncio import Redis


DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "3600"))

password_hash = PasswordHash.recommended()
redis_client: Redis | None = None


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class UserResponse(BaseModel):
    id: int
    email: EmailStr


def token_key(token: str) -> str:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"auth:session:{digest}"


@asynccontextmanager
async def lifespan(_: FastAPI):
    global redis_client

    redis_client = Redis.from_url(
        REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        socket_timeout=3,
        socket_connect_timeout=3,
    )

    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )

    yield

    if redis_client is not None:
        await redis_client.aclose()


app = FastAPI(title="Authentication Service", lifespan=lifespan)


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Redis unavailable")

    try:
        await redis_client.ping()
        with psycopg.connect(DATABASE_URL) as connection:
            connection.execute("SELECT 1")
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Dependency unavailable") from exc

    return {"status": "ok"}


@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
def register(credentials: Credentials) -> UserResponse:
    normalized_email = credentials.email.lower()
    hashed_password = password_hash.hash(credentials.password)

    try:
        with psycopg.connect(DATABASE_URL) as connection:
            row = connection.execute(
                """
                INSERT INTO users (email, password_hash)
                VALUES (%s, %s)
                RETURNING id, email
                """,
                (normalized_email, hashed_password),
            ).fetchone()
    except psycopg.errors.UniqueViolation:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with that email already exists",
        )

    assert row is not None
    return UserResponse(id=row[0], email=row[1])


@app.post("/login")
async def login(credentials: Credentials) -> dict[str, str]:
    normalized_email = credentials.email.lower()

    with psycopg.connect(DATABASE_URL) as connection:
        row = connection.execute(
            """
            SELECT id, email, password_hash
            FROM users
            WHERE email = %s
            """,
            (normalized_email,),
        ).fetchone()

    if row is None or not password_hash.verify(credentials.password, row[2]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    token = secrets.token_urlsafe(32)
    assert redis_client is not None

    await redis_client.setex(
        token_key(token),
        SESSION_TTL_SECONDS,
        str(row[0]),
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": str(SESSION_TTL_SECONDS),
    }


async def current_user(
    authorization: Annotated[str | None, Header()] = None,
) -> UserResponse:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token required",
        )

    token = authorization[7:].strip()
    if not token or len(token) > 512:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
        )

    assert redis_client is not None
    user_id = await redis_client.get(token_key(token))

    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid",
        )

    with psycopg.connect(DATABASE_URL) as connection:
        row = connection.execute(
            """
            SELECT id, email
            FROM users
            WHERE id = %s
            """,
            (int(user_id),),
        ).fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User no longer exists",
        )

    return UserResponse(id=row[0], email=row[1])


@app.get("/me", response_model=UserResponse)
async def me(user: Annotated[UserResponse, Depends(current_user)]) -> UserResponse:
    return user
