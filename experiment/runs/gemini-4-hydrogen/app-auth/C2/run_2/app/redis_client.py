import json
from uuid import UUID

from redis.asyncio import Redis

from app.config import Settings


class RedisStore:
    def __init__(self) -> None:
        self._client: Redis | None = None

    async def connect(self, settings: Settings) -> None:
        self._client = Redis.from_url(
            settings.redis_url.get_secret_value(),
            encoding="utf-8",
            decode_responses=True,
            socket_timeout=5.0,
            socket_connect_timeout=5.0,
        )
        await self._client.ping()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def client(self) -> Redis:
        if self._client is None:
            raise RuntimeError("Redis client is not initialized")
        return self._client

    async def store_session(self, jti: str, user_id: UUID, ttl_seconds: int) -> None:
        session_key = f"session:{jti}"
        payload = json.dumps({"user_id": str(user_id)})
        await self.client.setex(session_key, ttl_seconds, payload)

    async def session_exists(self, jti: str) -> bool:
        session_key = f"session:{jti}"
        return bool(await self.client.exists(session_key))

    async def cache_user(self, user_id: UUID, user_json: str, ttl_seconds: int) -> None:
        cache_key = f"user_cache:{user_id}"
        await self.client.setex(cache_key, ttl_seconds, user_json)

    async def get_cached_user(self, user_id: UUID) -> str | None:
        cache_key = f"user_cache:{user_id}"
        return await self.client.get(cache_key)

    async def ping(self) -> bool:
        return bool(await self.client.ping())
