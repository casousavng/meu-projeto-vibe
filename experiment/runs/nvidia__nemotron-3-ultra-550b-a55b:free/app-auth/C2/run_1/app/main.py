from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text
import redis.asyncio as redis
import jwt
import bcrypt
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from .database import get_db, init_db, close_db
from .schemas import UserRegister, UserLogin, UserResponse, TokenResponse
from .auth import create_access_token, verify_token, get_password_hash, verify_password

# Configuration from environment variables
SECRET_KEY = os.getenv("JWT_SECRET_KEY")
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
REDIS_TOKEN_TTL = int(os.getenv("REDIS_TOKEN_TTL", "1800"))  # 30 minutes

if not SECRET_KEY:
    raise RuntimeError("JWT_SECRET_KEY environment variable must be set")

redis_client: Optional[redis.Redis] = None
security = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global redis_client
    # Initialize database
    await init_db()
    # Initialize Redis connection pool
    redis_client = redis.from_url(REDIS_URL, encoding="utf-8", decode_responses=True)
    yield
    # Cleanup
    await close_db()
    if redis_client:
        await redis_client.close()


app = FastAPI(
    title="Auth Microservice",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials
    payload = verify_token(token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Check if token is blacklisted in Redis
    if redis_client and await redis_client.exists(f"blacklist:{token}"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token payload",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Fetch user from database
    result = await db.execute(
        text("SELECT id, email, created_at FROM users WHERE id = :user_id"),
        {"user_id": user_id},
    )
    user = result.mappings().first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return dict(user)


@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(user_data: UserRegister, db: AsyncSession = Depends(get_db)):
    # Check if user already exists
    result = await db.execute(
        text("SELECT id FROM users WHERE email = :email"),
        {"email": user_data.email},
    )
    if result.first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    # Hash password
    hashed_password = get_password_hash(user_data.password)
    # Insert user
    result = await db.execute(
        text(
            "INSERT INTO users (email, hashed_password) VALUES (:email, :hashed_password) "
            "RETURNING id, email, created_at"
        ),
        {"email": user_data.email, "hashed_password": hashed_password},
    )
    await db.commit()
    user = result.mappings().first()
    return UserResponse(**user)


@app.post("/login", response_model=TokenResponse)
async def login(user_data: UserLogin, db: AsyncSession = Depends(get_db)):
    # Fetch user
    result = await db.execute(
        text("SELECT id, email, hashed_password FROM users WHERE email = :email"),
        {"email": user_data.email},
    )
    user = result.mappings().first()
    if not user or not verify_password(user_data.password, user["hashed_password"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Create access token
    access_token = create_access_token(
        data={"sub": str(user["id"])}, expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    # Store token in Redis with TTL (for session tracking/revocation)
    if redis_client:
        await redis_client.setex(
            f"token:{access_token}", REDIS_TOKEN_TTL, str(user["id"])
        )
    return TokenResponse(access_token=access_token, token_type="bearer")


@app.get("/me", response_model=UserResponse)
async def get_me(current_user: dict = Depends(get_current_user)):
    return UserResponse(**current_user)


@app.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
        )
    token = credentials.credentials
    # Blacklist token in Redis
    if redis_client:
        # Get token expiry to set appropriate TTL
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            exp = payload.get("exp")
            if exp:
                ttl = max(exp - int(datetime.now(timezone.utc).timestamp()), 1)
                await redis_client.setex(f"blacklist:{token}", ttl, "1")
        except jwt.PyJWTError:
            pass
    return None


@app.get("/healthz")
async def health_check(db: AsyncSession = Depends(get_db)):
    # Check database connectivity
    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(status_code=503, detail="Database unavailable")
    # Check Redis connectivity
    if redis_client:
        try:
            await redis_client.ping()
        except Exception:
            raise HTTPException(status_code=503, detail="Redis unavailable")
    return {"status": "healthy"}
