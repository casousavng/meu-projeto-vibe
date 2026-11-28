from redis.asyncio import Redis

from app.config import settings
from app.schemas import UserOut


redis_client = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
)


def _session_key(jti: str) -> str:
    return f"session:{jti}"


def _user_key(user_id: str) -> str:
    return f"user:{user_id}"


async def store_session(jti: str, user_id: str, ttl_seconds: int) -> None:
    await redis_client.set(_session_key(jti), user_id, ex=ttl_seconds)


async def get_session_user_id(jti: str) -> str | None:
    return await redis_client.get(_session_key(jti))


async def get_cached_user(user_id: str) -> UserOut | None:
    raw = await redis_client.get(_user_key(user_id))
    if raw is None:
        return None
    return UserOut.model_validate_json(raw)


async def set_cached_user(user: UserOut) -> None:
    await redis_client.set(
        _user_key(str(user.id)),
        user.model_dump_json(),
        ex=settings.user_cache_ttl_seconds,
    )
