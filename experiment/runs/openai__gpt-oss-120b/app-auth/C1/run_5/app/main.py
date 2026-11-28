import os
from datetime import timedelta

import aioredis
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer
from passlib.context import CryptContext
from pydantic import BaseModel, EmailStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from . import auth, database, models, schemas

# ----------------------------------------------------------------------
# Configuration (environment variables)
# ----------------------------------------------------------------------
POSTGRES_DSN = os.getenv(
    "POSTGRES_DSN",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres",
)
REDIS_DSN = os.getenv("REDIS_DSN", "redis://redis:6379/0")
JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", "super-secret-key")
JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))

# ----------------------------------------------------------------------
# FastAPI app & dependencies
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Service")

# DB
engine = create_async_engine(POSTGRES_DSN, echo=False, future=True)
AsyncSessionLocal = sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)

# Redis
redis = aioredis.from_url(REDIS_DSN, decode_responses=True)

# Password hashing
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# OAuth2 scheme
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")


# Dependency: DB session
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


# Dependency: current user
async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> models.User:
    # Verify token exists in Redis
    user_id = await redis.get(f"token:{token}")
    if not user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    # Load user from DB
    user = await database.get_user_by_id(db, int(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------
@app.post("/register", response_model=schemas.UserOut, status_code=201)
async def register(user_in: schemas.UserCreate, db: AsyncSession = Depends(get_db)):
    # Check if email already exists
    existing = await database.get_user_by_email(db, user_in.email)
    if existing:
        raise HTTPException(status_code=400, detail="Email already registered")
    hashed_password = pwd_context.hash(user_in.password)
    user = models.User(email=user_in.email, hashed_password=hashed_password)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return schemas.UserOut.from_orm(user)


@app.post("/login", response_model=schemas.Token)
async def login(form: schemas.LoginForm, db: AsyncSession = Depends(get_db)):
    user = await database.get_user_by_email(db, form.email)
    if not user or not pwd_context.verify(form.password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect email or password")

    access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    access_token = jwt.encode(
        {"sub": str(user.id), "exp": auth.utcnow() + access_token_expires},
        JWT_SECRET_KEY,
        algorithm=JWT_ALGORITHM,
    )
    # Store token in Redis with same expiry
    await redis.setex(
        f"token:{access_token}",
        ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        str(user.id),
    )
    return schemas.Token(access_token=access_token, token_type="bearer")


@app.get("/me", response_model=schemas.UserOut)
async def read_me(current_user: models.User = Depends(get_current_user)):
    return schemas.UserOut.from_orm(current_user)
