import uuid

from redis.asyncio import Redis

from app.schemas import UserOut


class SessionCache:
    """Redis-backed session store and user-profile cache."""

    SESSION_PREFIX = "session:"
    USER_PREFIX = "user:"

    def __init__(self, redis: Redis, user_ttl: int) -> None:
        self._redis = redis
        self._user_ttl = user_ttl

    # ----- sessions -------------------------------------------------------
    async def create_session(self, session_id: str, user_id: uuid.UUID, ttl: int) -> None:
        await self._redis.set(f"{self.SESSION_PREFIX}{session_id}", str(user_id), ex=ttl)

    async def session_exists(self, session_id: str) -> bool:
        return await self._redis.exists(f"{self.SESSION_PREFIX}{session_id}") == 1

    async def revoke_session(self, session_id: str) -> None:
        await self._redis.delete(f"{self.SESSION_PREFIX}{session_id}")

    # ----- user profile cache ---------------------------------------------
    async def get_user(self, user_id: uuid.UUID) -> UserOut | None:
        raw = await self._redis.get(f"{self.USER_PREFIX}{user_id}")
        return UserOut.model_validate_json(raw) if raw else None

    async def set_user(self, user: UserOut) -> None:
        await self._redis.set(
            f"{self.USER_PREFIX}{user.id}",
            user.model_dump_json(),
            ex=self._user_ttl,
        )

    async def invalidate_user(self, user_id: uuid.UUID) -> None:
        await self._redis.delete(f"{self.USER_PREFIX}{user_id}")
