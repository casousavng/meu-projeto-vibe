import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app import cache
from app.config import get_settings
from app.database import DbSession
from app.models import User
from app.schemas import UserOut

bearer_scheme = HTTPBearer(auto_error=False)
settings = get_settings()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserOut:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    # 1. Resolve token -> user_id via Redis session store.
    user_id = await cache.get_session_user_id(credentials.credentials)
    if user_id is None:
        raise _unauthorized()

    # 2. Try the cached user profile.
    cached = await cache.get_cached_user(user_id)
    if cached is not None:
        user = UserOut.model_validate_json(cached)
        if not user.is_active:
            raise _unauthorized()
        return user

    # 3. Cache miss: load from PostgreSQL and populate the cache.
    result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
    db_user = result.scalar_one_or_none()
    if db_user is None or not db_user.is_active:
        raise _unauthorized()

    user = UserOut.model_validate(db_user)
    await cache.cache_user(
        user_id, user.model_dump_json(), settings.user_cache_ttl_seconds
    )
    return user


CurrentUser = Annotated[UserOut, Depends(get_current_user)]
