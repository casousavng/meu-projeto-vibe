import uuid

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import cache_user, get_cached_user, get_session_user_id
from app.config import get_settings
from app.database import get_db
from app.models import User
from app.schemas import UserOut
from app.security import decode_access_token

_bearer = HTTPBearer(auto_error=False)


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> UserOut:
    if creds is None or creds.scheme.lower() != "bearer":
        raise _unauthorized()

    # 1. Verify JWT signature, expiry, issuer.
    try:
        claims = decode_access_token(creds.credentials)
    except jwt.PyJWTError:
        raise _unauthorized()

    user_id: str = claims["sub"]
    session_id: str = claims["sid"]

    # 2. Verify the server-side session still exists (enables revocation).
    session_user = await get_session_user_id(redis, session_id)
    if session_user is None or session_user != user_id:
        raise _unauthorized()

    # 3. Serve user profile from cache when possible.
    cached = await get_cached_user(redis, user_id)
    if cached is not None:
        if not cached.get("is_active", False):
            raise _unauthorized()
        return UserOut(**cached)

    # 4. Cache miss: load from PostgreSQL and repopulate cache.
    user = await db.get(User, uuid.UUID(user_id))
    if user is None or not user.is_active:
        raise _unauthorized()

    out = UserOut.model_validate(user)
    await cache_user(
        redis,
        user_id,
        out.model_dump(mode="json"),
        ttl=get_settings().user_cache_ttl_seconds,
    )
    return out
