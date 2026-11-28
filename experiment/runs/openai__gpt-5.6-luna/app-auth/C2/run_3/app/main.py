import hashlib
import os
import secrets
from contextlib import asynccontextmanager
from typing import Annotated

import redis.asyncio as redis
from fastapi import Depends, FastAPI, Header, HTTPException, status
from passlib.context import CryptContext
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, EmailStr, Field


DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "3600"))

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")
db_pool: AsyncConnectionPool | None = None
redis_client: redis.Redis | None = None


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserResponse(BaseModel):
    id: int
    email: EmailStr


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


@asynccontextmanager
async def lifespan(_: FastAPI):
    global db_pool, redis_client

    db_pool = AsyncConnectionPool(
        conninfo=DATABASE_URL,
        min_size=1,
        max_size=10,
        open=False,
        kwargs={"row_factory": dict_row},
    )
    await db_pool.open()

    async with db_pool.connection() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await connection.commit()

    redis_client = redis.from_url(
        REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        socket_timeout=2,
        health_check_interval=30,
    )

    yield

    await redis_client.aclose()
    await db_pool.close()


app = FastAPI(
    title="Authentication Service",
    version="1.0.0",
    lifespan=lifespan,
)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def get_current_user(
    authorization: Annotated[str | None, Header()] = None,
) -> UserResponse:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
        )

    token = authorization[7:].strip()
    if not token or len(token) > 512:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid bearer token",
        )

    assert redis_client is not None
    user_id = await redis_client.get(f"session:{hash_token(token)}")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        )

    assert db_pool is not None
    async with db_pool.connection() as connection:
        user = await connection.execute(
            "SELECT id, email FROM users WHERE id = %s",
            (int(user_id),),
        )
        row = await user.fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User no longer exists",
        )

    return UserResponse(id=row["id"], email=row["email"])


@app.get("/healthz")
async def healthz():
    assert redis_client is not None
    assert db_pool is not None

    await redis_client.ping()
    async with db_pool.connection() as connection:
        await connection.execute("SELECT 1")

    return {"status": "ok"}


@app.post("/register", response_model=UserResponse, status_code=201)
async def register(payload: RegisterRequest):
    assert db_pool is not None

    normalized_email = payload.email.lower()
    password_hash = pwd_context.hash(payload.password)

    try:
        async with db_pool.connection() as connection:
            result = await connection.execute(
                """
                INSERT INTO users (email, password_hash)
                VALUES (%s, %s)
                RETURNING id, email
                """,
                (normalized_email, password_hash),
            )
            row = await result.fetchone()
            await connection.commit()
    except Exception as exc:
        # Avoid exposing database details to clients.
        if "unique" in str(exc).lower():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Email is already registered",
            ) from None
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Registration temporarily unavailable",
        ) from None

    return UserResponse(id=row["id"], email=row["email"])


@app.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest):
    assert db_pool is not None

    normalized_email = payload.email.lower()

    async with db_pool.connection() as connection:
        result = await connection.execute(
            """
            SELECT id, email, password_hash
            FROM users
            WHERE email = %s
            """,
            (normalized_email,),
        )
        user = await result.fetchone()

    if user is None or not pwd_context.verify(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    raw_token = secrets.token_urlsafe(32)
    assert redis_client is not None
    await redis_client.setex(
        f"session:{hash_token(raw_token)}",
        SESSION_TTL_SECONDS,
        str(user["id"]),
    )

    return TokenResponse(
        access_token=raw_token,
        expires_in=SESSION_TTL_SECONDS,
    )


@app.get("/me", response_model=UserResponse)
async def me(user: UserResponse = Depends(get_current_user)):
    return user
