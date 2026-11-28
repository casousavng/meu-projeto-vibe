import uuid

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import SessionCache
from app.config import get_settings
from app.database import get_db
from app.models import User
from app.schemas import UserOut
from app.security import decode_access_token

bearer_scheme = HTTPBearer(auto_error=False)


def get_cache(request: Request) -> SessionCache:
    settings = get_settings()
    return SessionCache(request.app.state.redis, user_ttl=settings.user_cache_ttl_seconds)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
    cache: SessionCache = Depends(get_cache),
) -> UserOut:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    settings = get_settings()
    try:
        claims = decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized()

    session_id = claims["sid"]
    try:
        user_id = uuid.UUID(claims["sub"])
    except ValueError:
        raise _unauthorized()

    # The session must still exist in Redis (enables server-side revocation).
    if not await cache.session_exists(session_id):
        raise _unauthorized()

    cached = await cache.get_user(user_id)
    if cached is not None:
        return cached

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized()

    profile = UserOut.model_validate(user)
    await cache.set_user(profile)
    return profile
