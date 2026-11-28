=== FILE: requirements.txt ===
```txt
fastapi==0.115.0
uvicorn[standard]==0.31.0
sqlalchemy==2.0.36
asyncpg==0.30.0
aioredis==2.0.1
python-jose==3.3.0
passlib[bcrypt]==1.7.4
pydantic==2.9.2
python-dotenv==1.0.1
```

=== FILE: Dockerfile ===
```dockerfile
# Use the official lightweight Python image
FROM python:3.12-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE 1
ENV PYTHONUNBUFFERED 1

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create app directory
WORKDIR /app

# Copy requirements and install
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the application code
COPY ./app ./app

# Expose the port FastAPI will run on
EXPOSE 8000

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: app/database.py ===
```python
import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker, declarative_base

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+asyncpg://postgres:postgres@db:5432/auth_db")

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
async_session = sessionmaker(
    engine, expire_on_commit=False, class_=AsyncSession
)

Base = declarative_base()
```

=== FILE: app/models.py ===
```python
from datetime import datetime
from sqlalchemy import Column, Integer, String, DateTime
from .database import Base

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)
```

=== FILE: app/schemas.py ===
```python
from pydantic import BaseModel, EmailStr, Field

class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8)

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class UserOut(BaseModel):
    id: int
    email: EmailStr
    created_at: str

    class Config:
        orm_mode = True
```

=== FILE: app/auth.py ===
```python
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
```

=== FILE: app/main.py ===
```python
import os
from fastapi import FastAPI, Depends, HTTPException, status, Header
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

from . import schemas, auth, models
from .database import engine, async_session, Base

app = FastAPI(title="Auth Microservice")

# Create tables on startup
@app.on_event("startup")
async def on_startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

# Security scheme for /me endpoint
bearer_scheme = HTTPBearer(auto_error=False)

async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme)
):
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing or invalid token")
    session_id = credentials.credentials
    user = await auth.get_user_from_session(session_id)
    if not user:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired session")
    return user

@app.post("/register", status_code=status.HTTP_201_CREATED, response_model=schemas.UserOut)
async def register(user_in: schemas.UserCreate):
    existing = await auth.get_user_by_email(user_in.email)
    if existing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email already registered")
    user = await auth.create_user(user_in.email, user_in.password)
    return user

@app.post("/login")
async def login(user_in: schemas.UserLogin):
    user = await auth