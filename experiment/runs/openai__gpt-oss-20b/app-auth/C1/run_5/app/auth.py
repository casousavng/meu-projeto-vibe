import os
import uuid
import hashlib
import hmac
import time
from datetime import datetime, timedelta
from typing import Optional

import aioredis
from passlib.context import CryptContext
from jose import jwt, JWTError

from .database import async_session
from .models import User

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# Redis client
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
redis = aioredis.from_url(REDIS_URL, encoding="utf-8", decode_responses=True)

# JWT settings
SECRET_KEY = os.getenv("SECRET_KEY", "super-secret-key")
ALGORITHM = "HS256"
SESSION_EXPIRE_SECONDS = int(os.getenv("SESSION_EXPIRE_SECONDS", 86400))  # 24h

async def get_user_by_email(email: str) -> Optional[User]:
    async with async_session() as session:
        result = await session.execute(
            User.__table__.select().where(User.email == email)
        )
        return result.scalar_one_or_none()

async def create_user(email: str, password: str) -> User:
    hashed_password = pwd_context.hash(password)
    new_user = User(email=email, hashed_password=hashed_password)
    async with async_session() as session:
        session.add(new_user)
        await session.commit()
        await session.refresh(new_user)
    return new_user

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

async def create_session(user_id: int) -> str:
    session_id = str(uuid.uuid4())
    key = f"session:{session_id}"
    await redis.set(key, user_id, ex=SESSION_EXPIRE_SECONDS)
    return session_id

async def get_user_from_session(session_id: str) -> Optional[User]:
    key = f"session:{session_id}"
    user_id = await redis.get(key)
    if not user_id:
        return None
    async with async_session() as session:
        result = await session.execute(
            User.__table__.select().where(User.id == int(user_id))
        )
        return result.scalar_one_or_none()

async def invalidate_session(session_id: str):
    key = f"session:{session_id}"
    await redis.delete(key)
