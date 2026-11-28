#!/usr/bin/env python3
import os
from datetime import datetime, timedelta
from typing import Optional

import asyncpg
import aioredis
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from passlib.context import CryptContext
from pydantic import BaseModel, Field, ValidationError

# ----------------------------------------------------------------------
# Configuration (environment variables – no hard‑coded secrets)
# ----------------------------------------------------------------------
DB_DSN = (
    f"postgresql://{os.getenv('DB_USER')}:{os.getenv('DB_PASSWORD')}"
    f"@{os.getenv('DB_HOST')}:{os.getenv('DB_PORT', '5432')}/{os.getenv('DB_NAME')}"
)
REDIS_DSN = f"redis://{os.getenv('REDIS_HOST', 'redis')}:{os.getenv('REDIS_PORT', '6379')}"
JWT_SECRET = os.getenv("JWT_SECRET")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXP_MINUTES = int(os.getenv("JWT_EXP_MINUTES", "15"))

# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Service")

# ----------------------------------------------------------------------
# Security utilities
# ----------------------------------------------------------------------
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
bearer_scheme = HTTPBearer()


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    return pwd_context.verify(plain, hashed)


def create_access_token(username: str) -> str:
    expire = datetime.utcnow() + timedelta(minutes=JWT_EXP_MINUTES)
    to_encode = {"sub": username, "exp": expire}
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication token",
        ) from exc


# ----------------------------------------------------------------------
# Pydantic models
# ----------------------------------------------------------------------
class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserResponse(BaseModel):
    username: str


# ----------------------------------------------------------------------
# Database & Redis connection pools (initialized on startup)
# ----------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(dsn=DB_DSN, min_size=1, max_size=5)
    app.state.redis = await aioredis.from_url(REDIS_DSN, decode_responses=True)


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()
    await app.state.redis.close()


# ----------------------------------------------------------------------
# Helper functions
# ----------------------------------------------------------------------
async def get_user(username: str) -> Optional[dict]:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, username, password_hash FROM users WHERE username = $1", username
        )
        return dict(row) if row else None


async def create_user(username: str, password_hash: str):
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO users (username, password_hash) VALUES ($1, $2)",
            username,
            password_hash,
        )


async def store_token(token: str, username: str):
    await app.state.redis.setex(
        f"token:{token}", JWT_EXP_MINUTES * 60, username
    )  # TTL in seconds


async def token_is_valid(token: str) -> bool:
    return await app.state.redis.exists(f"token:{token}") == 1


# ----------------------------------------------------------------------
# Endpoints
# ----------------------------------------------------------------------
@app.post("/register", status_code=201, response_model=UserResponse)
async def register(payload: RegisterRequest):
    if await get_user(payload.username):
        raise HTTPException(status_code=400, detail="Username already exists")
    hashed = hash_password(payload.password)
    await create_user(payload.username, hashed)
    return UserResponse(username=payload.username)


@app.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest):
    user = await get_user(payload.username)
    if not user or not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_access_token(user["username"])
    await store_token(token, user["username"])
    return TokenResponse(access_token=token)


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
):
    token = credentials.credentials
    payload = decode_access_token(token)
    return payload["sub"]


@app.get("/me", response_model=UserResponse)
async def me(username: str = Depends(get_current_user)):
    # Verify token still present in Redis (revocation support)
    token = Request.scope["auth"]["credentials"]  # FastAPI stores token here
    if not await token_is_valid(token):
        raise HTTPException(status_code=401, detail="Token revoked or expired")
    return UserResponse(username=username)


@app.get("/health")
async def health():
    # Simple health check – DB & Redis connectivity
    try:
        async with app.state.db_pool.acquire() as conn:
            await conn.execute("SELECT 1")
        await app.state.redis.ping()
    except Exception:
        raise HTTPException(status_code=503, detail="Unhealthy")
    return {"status": "ok"}
