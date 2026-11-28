"""Authentication endpoints: /register, /login, /me, /logout."""

import uuid
from typing import Annotated

import jwt as pyjwt
from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import get_settings
from ..database import get_db
from ..dependencies import CREDENTIALS_EXCEPTION, CurrentUser, bearer_scheme
from ..models import User
from ..redis_client import get_redis, login_attempts_key, session_key
from ..schemas import TokenResponse, UserLogin, UserOut, UserRegister
from ..security import (
    create_access_token,
    decode_token,
    hash_password,
    verify_dummy_password,
    verify_password,
)

settings = get_settings()
router = APIRouter(tags=["auth"])


async def _enforce_login_rate_limit(redis: Redis, email: str) -> None:
    key = login_attempts_key(email)
    attempts = await redis.incr(key)
    if attempts == 1:
        await redis.expire(key, settings.login_attempt_window_seconds)
    if attempts > settings.login_max_attempts:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many login attempts. Try again later.",
        )


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(
    payload: UserRegister,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    email = payload.email.lower()

    existing = await db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    user = User(
        email=email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    await db.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: UserLogin,
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> TokenResponse:
    email = payload.email.lower()
    await _enforce_login_rate_limit(redis, email)

    user = await db.scalar(select(User).where(User.email == email))
    if user is None:
        verify_dummy_password(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    if not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled",
        )

    token, jti, ttl = create_access_token(subject=str(user.id))

    # Cache the session in Redis; /me rejects tokens whose session is gone.
    await redis.set(session_key(jti), str(user.id), ex=ttl)
    await redis.delete(login_attempts_key(email))

    return TokenResponse(access_token=token, expires_in=ttl)


@router.get("/me", response_model=UserOut)
async def read_me(current_user: CurrentUser) -> User:
    return current_user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> Response:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise CREDENTIALS_EXCEPTION

    try:
        payload = decode_token(credentials.credentials)
    except pyjwt.PyJWTError:
        raise CREDENTIALS_EXCEPTION

    jti = payload.get("jti")
    if jti:
        await redis.delete(session_key(jti))

    return Response(status_code=status.HTTP_204_NO_CONTENT)
