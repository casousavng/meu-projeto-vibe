import uuid
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .database import get_db
from .models import User
from .redis_client import get_cached_user, session_exists
from .schemas import UserRead
from .security import decode_token

bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=_UNAUTHORIZED_HEADERS,
    )


async def get_token_payload(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> dict:
    """Validate the bearer token signature/claims and return its payload."""
    if credentials is None or not credentials.credentials:
        raise _unauthorized("Not authenticated")

    try:
        payload = decode_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Token has expired")
    except jwt.PyJWTError:
        raise _unauthorized("Invalid token")

    if payload.get("type") != "access":
        raise _unauthorized("Invalid token type")
    if not payload.get("jti") or not payload.get("sub"):
        raise _unauthorized("Malformed token claims")

    return payload


async def get_current_user(
    payload: Annotated[dict, Depends(get_token_payload)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    """Resolve the caller, enforcing Redis-backed session validity."""
    jti: str = payload["jti"]
    user_id: str = payload["sub"]

    if not await session_exists(jti):
        raise _unauthorized("Session expired or revoked")

    cached = await get_cached_user(user_id)
    if cached is not None:
        return UserRead.model_validate(cached)

    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise _unauthorized("Invalid token subject")

    user = await db.scalar(select(User).where(User.id == uid))
    if user is None or not user.is_active:
        raise _unauthorized("User not found or inactive")

    return UserRead.model_validate(user)
