import os
import secrets
from contextlib import asynccontextmanager

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field
from pwdlib import PasswordHash
from redis.asyncio import Redis


password_hash = PasswordHash.recommended()

SESSION_TTL_SECONDS = int(os.environ["SESSION_TTL_SECONDS"])
DB_DSN = os.environ["DB_DSN"]
REDIS_URL = os.environ["REDIS_URL"]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserResponse(BaseModel):
    id: int
    email: EmailStr


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db = await asyncpg.create_pool(
        dsn=DB_DSN,
        min_size=1,
        max_size=10,
        command_timeout=5,
    )
    app.state.redis = Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_timeout=5,
        socket_connect_timeout=5,
    )

    async with app.state.db.acquire() as connection:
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

    yield

    await app.state.redis.aclose()
    await app.state.db.close()


app = FastAPI(
    title="Authentication Service",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


def get_db(request: Request) -> asyncpg.Pool:
    return request.app.state.db


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


def extract_bearer_token(request: Request) -> str:
    authorization = request.headers.get("Authorization", "")
    scheme, _, token = authorization.partition(" ")

    if scheme.lower() != "bearer" or not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return token


@app.get("/health")
async def health(
    db: asyncpg.Pool = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    try:
        async with db.acquire() as connection:
            await connection.fetchval("SELECT 1")
        await redis.ping()
    except Exception:
        raise HTTPException(status_code=503, detail="Service unavailable")

    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db: asyncpg.Pool = Depends(get_db),
):
    email = payload.email.lower()
    hashed_password = password_hash.hash(payload.password)

    try:
        async with db.acquire() as connection:
            row = await connection.fetchrow(
                """
                INSERT INTO users (email, password_hash)
                VALUES ($1, $2)
                RETURNING id, email
                """,
                email,
                hashed_password,
            )
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )

    return UserResponse(id=row["id"], email=row["email"])


@app.post("/login", response_model=LoginResponse)
async def login(
    payload: LoginRequest,
    db: asyncpg.Pool = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    email = payload.email.lower()

    async with db.acquire() as connection:
        user = await connection.fetchrow(
            """
            SELECT id, email, password_hash
            FROM users
            WHERE email = $1
            """,
            email,
        )

    if user is None or not password_hash.verify(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = secrets.token_urlsafe(32)
    await redis.setex(
        f"session:{token}",
        SESSION_TTL_SECONDS,
        str(user["id"]),
    )

    return LoginResponse(
        access_token=token,
        expires_in=SESSION_TTL_SECONDS,
    )


@app.get("/me", response_model=UserResponse)
async def me(
    request: Request,
    db: asyncpg.Pool = Depends(get_db),
    redis: Redis = Depends(get_redis),
):
    token = extract_bearer_token(request)
    user_id = await redis.get(f"session:{token}")

    if user_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )

    async with db.acquire() as connection:
        user = await connection.fetchrow(
            """
            SELECT id, email
            FROM users
            WHERE id = $1
            """,
            int(user_id),
        )

    if user is None:
        await redis.delete(f"session:{token}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return UserResponse(id=user["id"], email=user["email"])
