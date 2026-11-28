import uuid

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import get_cached_user, get_session_user_id, set_cached_user
from app.database import get_db
from app.models import User
from app.schemas import UserOut
from app.security import decode_access_token


bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    if credentials is None:
        raise _unauthorized()

    try:
        claims = decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise _unauthorized()

    # The Redis session is the source of truth for revocation/expiry.
    user_id = await get_session_user_id(claims["jti"])
    if user_id is None or user_id != claims["sub"]:
        raise _unauthorized()

    cached = await get_cached_user(user_id)
    if cached is not None:
        if not cached.is_active:
            raise _unauthorized()
        return cached

    result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise _unauthorized()

    user_out = UserOut.model_validate(user)
    await set_cached_user(user_out)
    return user_out
