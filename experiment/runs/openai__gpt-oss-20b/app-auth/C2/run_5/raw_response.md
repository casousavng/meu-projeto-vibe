=== FILE: app/main.py ===
```python
#!/usr/bin/env python
# -*- coding: utf-8 -*-

import os
import asyncio
from datetime import datetime, timedelta
from typing import Optional

import asyncpg
import aioredis
from fastapi import FastAPI, HTTPException, Depends, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, constr
from passlib.context import CryptContext
from jose import jwt, JWTError

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "authdb")

REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", None)

JWT_SECRET = os.getenv("JWT_SECRET", "change-me")
JWT_ALGORITHM = "HS256"
JWT_EXPIRATION_MINUTES = 60

# --------------------------------------------------------------------------- #
# FastAPI app
# --------------------------------------------------------------------------- #
app = FastAPI(title="Auth Service")

# --------------------------------------------------------------------------- #
# Security
# --------------------------------------------------------------------------- #
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

# --------------------------------------------------------------------------- #
# Database & Redis pools
# --------------------------------------------------------------------------- #
db_pool: Optional[asyncpg.pool.Pool] = None
redis_pool: Optional[aioredis.Redis] = None

@app.on_event("startup")
async def startup():
    global db_pool, redis_pool
    db_pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        min_size=1,
        max_size=10,
    )
    redis_pool = await aioredis.from_url(
        f"redis://{REDIS_HOST}:{REDIS_PORT}",
        password=REDIS_PASSWORD,
        encoding="utf-8",
        decode_responses=True,
    )
    # Ensure users table exists
    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """)

@app.on_event("shutdown")
async def shutdown():
    if db_pool:
        await db_pool.close()
    if redis_pool:
        await redis_pool.close()

# --------------------------------------------------------------------------- #
# Pydantic models
# --------------------------------------------------------------------------- #
class UserCreate(BaseModel):
    username: constr(min_length=3, max_length=30)
    password: constr(min_length=8, max_length=128)

class UserOut(BaseModel):
    id: int
    username: str
    created_at: datetime

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

