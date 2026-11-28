"""Reusable FastAPI dependencies."""

import uuid
from typing import Annotated

import jwt as pyjwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from .database import get_db
from .models import User
from .redis_client import get_redis, session_key
from .security import decode_token

bearer_scheme = HTTPBearer(auto_error=False)

CREDENTIALS_EXCEPTION = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Could not validate credentials",
    headers={"WWW-Authenticate": "Bearer"},
)


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
    redis: Annotated[Redis, Depends(get_redis)],
) -> User:
    """Validate the bearer token, confirm the Redis session, load the user."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise CREDENTIALS_EXCEPTION

    try:
        payload = decode_token(credentials.credentials)
    except pyjwt.PyJWTError:
        raise CREDENTIALS_EXCEPTION

    jti = payload.get("jti")
    subject = payload.get("sub")
    if not jti or not subject:
        raise CREDENTIALS_EXCEPTION

    # Session must still exist in Redis (revoked/expired tokens are rejected).
    session_user_id = await redis.get(session_key(jti))
    if session_user_id is None or session_user_id != subject:
        raise CREDENTIALS_EXCEPTION

    try:
        user_id = uuid.UUID(subject)
    except (ValueError, TypeError):
        raise CREDENTIALS_EXCEPTION

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise CREDENTIALS_EXCEPTION

    return user


CurrentUser = Annotated[User, Depends(get_current_user)]
