=== FILE: app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel
import os
import asyncio
import aioredis
import asyncpg
from datetime import datetime, timedelta
from jose import jwt, JWTError
from passlib.context import CryptContext

# Environment variables
DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_USER = os.getenv("DB_USER", "postgres")
DB_PASSWORD = os.getenv("DB_PASSWORD", "")
DB_NAME = os.getenv("DB_NAME", "authdb")

REDIS_HOST = os.getenv("REDIS_HOST", "localhost")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "")

JWT_SECRET = os.getenv("JWT_SECRET", "supersecret")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "30"))

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")

app = FastAPI(title="Auth Service")

# Database pool
db_pool: asyncpg.Pool = None
# Redis pool
redis_pool: aioredis.Redis = None

class UserCreate(BaseModel):
    username: str
    password: str

class Token(BaseModel):
    access_token: str
    token_type: str

class User(BaseModel):
    id: int
    username: str
    created_at: datetime

async def get_db() -> asyncpg.Connection:
    return await db_pool.acquire()

async def release_db(conn: asyncpg.Connection):
    await db_pool.release(conn)

async def get_current_user(token: str = Depends(oauth2_scheme)) -> User:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        username: str = payload.get("sub")
        if username is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    except JWTError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token")
    # Verify token exists in Redis
    if not await redis_pool.exists(token):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired or revoked")
    # Fetch user from DB
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow("SELECT id, username, created_at FROM users WHERE username=$1", username)
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
        return User(id=row["id"], username=row["username"], created_at=row["created_at"])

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
    # Create users table if not exists
    async with db_pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username TEXT UNIQUE NOT NULL,
                hashed_password TEXT NOT NULL,
                created_at TIMESTAMP NOT NULL DEFAULT NOW()
            );
        """)

@app.on_event("shutdown")
async def shutdown():
    await db_pool.close()
    await redis_pool.close()

@app.post("/register", status_code=201)
async def register(user: UserCreate):
    hashed = pwd_context.hash(user.password)
    async with db_pool.acquire() as conn:
        try:
            await conn.execute(
                "INSERT INTO users (username, hashed_password) VALUES ($1, $2)",
                user.username,
                hashed,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Username already registered")
    return {"msg": "User registered successfully"}

@app.post("/login", response_model=Token)
async def login(user: UserCreate):
    async with db_pool.acquire() as