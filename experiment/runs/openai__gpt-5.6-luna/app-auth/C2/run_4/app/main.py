import hashlib
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated

import redis.asyncio as redis
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from psycopg import AsyncConnection
from psycopg.rows import dict_row


DATABASE_URL = os.environ["DATABASE_URL"]
REDIS_URL = os.environ["REDIS_URL"]
SESSION_TTL_SECONDS = int(os.getenv("SESSION_TTL_SECONDS", "3600"))

password_hasher = PasswordHasher()
bearer_scheme = HTTPBearer(auto_error=False)
redis_client: redis.Redis


class UserInput(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=128)


class UserResponse(BaseModel):
    id: int
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class SessionUser(BaseModel):
    id: int
    email: str
    created_at: datetime


def normalize_email(email: str) -> str:
    normalized = email.strip().lower()
    if "@" not in normalized or normalized.startswith("@") or normalized.endswith("@"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid email address",
        )
    return normalized


def user_from_row(row: dict) -> UserResponse:
    return UserResponse(
        id=row["id"],
        email=row["email"],
        created_at=row["created_at"],
    )


def token_key(token: str) -> str:
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    return f"auth:session:{digest}"


@asynccontextmanager
async def lifespan(_: FastAPI):
    global redis_client

    redis_client = redis.from_url(
        REDIS_URL,
        encoding="utf-8",
        decode_responses=True,
        health_check_interval=30,
    )

    async with await AsyncConnection.connect(DATABASE_URL) as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id BIGSERIAL PRIMARY KEY,
                email VARCHAR(320) NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
            """
        )
        await connection.commit()

    await redis_client.ping()
    yield
    await redis_client.aclose()


app = FastAPI(title="Authentication Service", lifespan=lifespan)


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    await redis_client.ping()
    async with await AsyncConnection.connect(DATABASE_URL) as connection:
        await connection.execute("SELECT 1")
    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(payload: UserInput) -> UserResponse:
    email = normalize_email(payload.email)

    try:
        password_hash = password_hasher.hash(payload.password)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to process password",
        ) from exc

    async with await AsyncConnection.connect(
        DATABASE_URL, row_factory=dict_row
    ) as connection:
        try:
            cursor = await connection.execute(
                """
                INSERT INTO users (email, password_hash)
                VALUES (%s, %s)
                RETURNING id, email, created_at
                """,
                (email, password_hash),
            )
            row = await cursor.fetchone()
            await connection.commit()
        except Exception as exc:
            await connection.rollback()
            if "duplicate key" in str(exc).lower():
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="User already exists",
                ) from exc
            raise

    return user_from_row(row)


@app.post("/login", response_model=TokenResponse)
async def login(payload: UserInput) -> TokenResponse:
    email = normalize_email(payload.email)

    async with await AsyncConnection.connect(
        DATABASE_URL, row_factory=dict_row
    ) as connection:
        cursor = await connection.execute(
            """
            SELECT id, email, password_hash, created_at
            FROM users
            WHERE email = %s
            """,
            (email,),
        )
        user = await cursor.fetchone()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    try:
        password_hasher.verify(user["password_hash"], payload.password)
    except (VerifyMismatchError, VerificationError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    access_token = secrets.token_urlsafe(32)
    session = SessionUser(
        id=user["id"],
        email=user["email"],
        created_at=user["created_at"],
    )

    await redis_client.setex(
        token_key(access_token),
        SESSION_TTL_SECONDS,
        session.model_dump_json(),
    )

    return TokenResponse(
        access_token=access_token,
        expires_in=SESSION_TTL_SECONDS,
    )


async def current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None,
        Depends(bearer_scheme),
    ],
) -> SessionUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    raw_session = await redis_client.get(token_key(credentials.credentials))
    if raw_session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )

    try:
        return SessionUser.model_validate(json.loads(raw_session))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
        ) from exc


@app.get("/me", response_model=UserResponse)
async def me(user: Annotated[SessionUser, Depends(current_user)]) -> UserResponse:
    return UserResponse(
        id=user.id,
        email=user.email,
        created_at=user.created_at,
    )
