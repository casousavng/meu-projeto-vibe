import os
from datetime import datetime, timedelta

import aioredis
from fastapi import Depends, FastAPI, HTTPException, status, Request
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from jose import JWTError, jwt
from passlib.context import CryptContext
from pydantic import BaseModel, EmailStr
from sqlalchemy.exc import IntegrityError

from . import models, schemas, database, auth

# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Auth Microservice")

# ----------------------------------------------------------------------
# Dependencies
# ----------------------------------------------------------------------
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/login")

# ----------------------------------------------------------------------
# Startup / shutdown
# ----------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    # Create DB tables
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

    # Init Redis connection pool
    app.state.redis = await aioredis.from_url(
        os.getenv("REDIS_URL", "redis://redis:6379/0"),
        encoding="utf-8",
        decode_responses=True,
    )

@app.on_event("shutdown")
async def shutdown():
    await app.state.redis.close()


# ----------------------------------------------------------------------
# Helper functions
# ----------------------------------------------------------------------
def get_password_hash(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


async def create_access_token(data: dict, expires_delta: timedelta | None = None):
    to_encode = data.copy()
    expire = datetime.utcnow() + (expires_delta or timedelta(minutes=15))
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(
        to_encode,
        os.getenv("JWT_SECRET_KEY", "super-secret-key"),
        algorithm=os.getenv("JWT_ALGORITHM", "HS256"),
    )
    return encoded_jwt


async def get_current_user(
    token: str = Depends(oauth2_scheme), request: Request = None
) -> models.User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(
            token,
            os.getenv("JWT_SECRET_KEY", "super-secret-key"),
            algorithms=[os.getenv("JWT_ALGORITHM", "HS256")],
        )
        user_id: int = payload.get("sub")
        if user_id is None:
            raise credentials_exception
    except JWTError:
        raise credentials_exception

    # Verify token exists in Redis (i.e., not revoked/expired)
    redis = request.app.state.redis
    stored_user_id = await redis.get(f"token:{token}")
    if stored_user_id != str(user_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is invalid or expired",
        )

    async with database.AsyncSessionLocal() as session:
        result = await session.get(models.User, user_id)
        if result is None:
            raise credentials_exception
        return result


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------
@app.post("/register", response_model=schemas.UserOut, status_code=status.HTTP_201_CREATED)
async def register(user_in: schemas.UserCreate):
    async with database.AsyncSessionLocal() as session:
        async with session.begin():
            hashed_password = get_password_hash(user_in.password)
            user = models.User(email=user_in.email, hashed_password=hashed_password)
            session.add(user)
            try:
                await session.flush()
            except IntegrityError:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Email already registered",
                )
            await session.refresh(user)
            return schemas.UserOut.from_orm(user)


@app.post("/login", response_model=schemas.Token)
async def login(form_data: OAuth2PasswordRequestForm = Depends()):
    async with database.AsyncSessionLocal() as session:
        result = await session.execute(
            models.select(models.User).where(models.User.email == form_data.username)
        )
        user = result.scalar_one_or_none()
        if not user or not verify_password(form_data.password, user.hashed_password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect email or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        access_token_expires = timedelta(
            minutes=int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", "60"))
        )
        access_token = await create_access_token(
            data={"sub": str(user.id)}, expires_delta=access_token_expires
        )
        # Store token in Redis with same TTL as JWT
        redis = app.state.redis
        await redis.setex(
            f"token:{access_token}",
            int(access_token_expires.total_seconds()),
            str(user.id),
        )
        return schemas.Token(access_token=access_token, token_type="bearer")


@app.get("/me", response_model=schemas.UserOut)
async def read_me(current_user: models.User = Depends(get_current_user)):
    return schemas.UserOut.from_orm(current_user)
