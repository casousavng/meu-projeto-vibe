from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy import select
import os
import uuid
import aioredis
from passlib.context import CryptContext

from .models import Base, User
from .schemas import UserCreate, UserOut, TokenResponse
from .database import get_db
from .auth import get_current_user

app = FastAPI(title="Auth Service")

# Dependency: Redis client
async def get_redis() -> aioredis.Redis:
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379")
    redis = await aioredis.from_url(redis_url, encoding="utf-8", decode_responses=True)
    try:
        yield redis
    finally:
        await redis.close()

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

@app.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(user_in: UserCreate, db: AsyncSession = Depends(get_db)):
    # Check if user already exists
    result = await db.execute(select(User).where(User.email == user_in.email))
    if result.scalars().first():
        raise HTTPException(status_code=400, detail="Email already registered")
    # Create user
    hashed_pw = pwd_context.hash(user_in.password)
    user = User(email=user_in.email, hashed_password=hashed_pw)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return UserOut(id=user.id, email=user.email)

@app.post("/login", response_model=TokenResponse)
async def login(user_in: UserCreate, db: AsyncSession = Depends(get_db), redis: aioredis.Redis = Depends(get_redis)):
    result = await db.execute(select(User).where(User.email == user_in.email))
    user = result.scalars().first()
    if not user or not pwd_context.verify(user_in.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    # Create session token
    token = str(uuid.uuid4())
    await redis.setex(f"session:{token}", int(os.getenv("SESSION_TTL", 3600)), user.id)
    return TokenResponse(access_token=token, token_type="bearer")

@app.get("/me", response_model=UserOut)
async def me(current_user: User = Depends(get_current_user)):
    return UserOut(id=current_user.id, email=current_user.email)
