"""Shared FastAPI dependencies."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app import redis_client
from app.config import get_settings
from app.database import get_session
from app.models import User
from app.security import TokenError, decode_token

settings = get_settings()

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}

bearer_scheme = HTTPBearer(
    auto_error=False, description="Access token returned by POST /login"
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_redis() -> Redis:
    return redis_client.get_redis()


RedisDep = Annotated[Redis, Depends(get_redis)]


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: SessionDep,
    redis: RedisDep,
) -> User:
    """Resolve the caller from the bearer token, honouring Redis revocation."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "not authenticated", headers=_UNAUTHORIZED_HEADERS
        )

    try:
        claims = decode_token(credentials.credentials, "access")
    except TokenError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, exc.detail, headers=_UNAUTHORIZED_HEADERS
        ) from exc

    jti = claims["jti"]

    # Redis is the source of truth: a deleted key means "revoked".
    session_record = await redis_client.load_session(jti)
    if session_record is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session expired or revoked",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid token subject", headers=_UNAUTHORIZED_HEADERS
        ) from exc

    if session_record.get("user_id") != str(user_id):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session does not match token subject",
            headers=_UNAUTHORIZED_HEADERS,
        )

    # Sliding window refresh.
    await redis_client.touch_session(jti, settings.access_token_ttl_seconds)

    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "user no longer exists", headers=_UNAUTHORIZED_HEADERS
        )
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")
    return user
