=== FILE: app/main.py ===
```python
from fastapi import FastAPI
from app.routers import router as api_router
from app.health import router as health_router

app = FastAPI(title="Auth Service")

app.include_router(api_router, prefix="/api")
app.include_router(health_router)
```

=== FILE: app/routers.py ===
```python
from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer
from pydantic import BaseModel, EmailStr
from typing import Optional
import uuid

from app.auth import (
    hash_password,
    verify_password,
    create_access_token,
    decode_access_token,
)
from app.database import get_user_by_email, create_user, get_user_by_id
from app.redis_client import get_redis_pool

router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/login")

class RegisterRequest(BaseModel):
    email: EmailStr
    password: str

class LoginRequest(BaseModel):
    email: EmailStr
    password: str

class UserResponse(BaseModel):
    id: uuid.UUID
    email: EmailStr

@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserResponse)
async def register(req: RegisterRequest):
    existing = await get_user_by_email(req.email)
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    hashed = hash_password(req.password)
    user = await create_user(req.email, hashed)
    return UserResponse(id=user.id, email=user.email)

@router.post("/login", response_model=UserResponse)
async def login(req: LoginRequest):
    user = await get_user_by_email(req.email)
    if not user or not verify_password(req.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token = create_access_token({"sub": str(user.id)})
    redis = await get_redis_pool()
    await redis.set(f"session:{user.id}:{token}", "1", expire=900)  # 15 min
    return UserResponse(id=user.id, email=user.email)

async def get_current_user(token: str = Depends(oauth2_scheme)):
    payload = decode_access_token(token)
    user_id = payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid token")
    redis = await get_redis_pool()
    exists = await redis.exists(f"session:{user_id}:{token}")
    if not exists:
        raise HTTPException(status_code=401, detail="Token revoked or expired")
    user = await get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user

@router.get("/me", response_model=UserResponse)
async def me(current_user=Depends(get_current_user)):
    return UserResponse(id=current_user.id, email=current_user.email)
```

=== FILE: app/auth.py ===
```python
import os
import uuid
from datetime import datetime, timedelta
from typing import Dict

from jose import jwt, JWTError
from passlib.context import CryptContext

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

JWT_SECRET = os.getenv("JWT_SECRET")
JWT_ALGORITHM = "HS256"
JWT_EXPIRATION_MINUTES = 15

def hash_password(password: str) -> str:
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)

def create_access_token(data: Dict) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=JWT_EXPIRATION_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, JWT_SECRET, algorithm=JWT_ALGORITHM)

def decode_access_token(token: str) -> Dict:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except JWTError:
        raise ValueError("Invalid token")
```

=== FILE: app/database.py ===
```python
import os
import asyncpg
from typing import Optional
import uuid

DB_HOST = os.getenv("DB_HOST")
DB_PORT = int(os.getenv("DB_PORT", 5432))
DB_NAME = os.getenv("DB_NAME")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")

_pool: Optional[asyncpg.pool.P