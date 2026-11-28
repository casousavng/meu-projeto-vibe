from typing import Optional
import redis.asyncio as aioredis


class RedisSessionStore:
    def __init__(self, redis_url: str) -> None:
        self._redis_url = redis_url
        self.client: Optional[aioredis.Redis] = None

    async def connect(self) -> None:
        self.client = aioredis.from_url(
            self._redis_url,
            encoding="utf-8",
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
        await self.client.ping()

    async def disconnect(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None

    async def healthcheck(self) -> bool:
        if self.client is None:
            return False
        return bool(await self.client.ping())

    @staticmethod
    def _session_key(jti: str) -> str:
        return f"auth:session:{jti}"

    async def store_session(self, jti: str, user_id: str, ttl_seconds: int) -> None:
        if self.client is None:
            raise RuntimeError("Redis client is not initialized")
        await self.client.setex(self._session_key(jti), ttl_seconds, user_id)

    async def get_session_user_id(self, jti: str) -> Optional[str]:
        if self.client is None:
            raise RuntimeError("Redis client is not initialized")
        return await self.client.get(self._session_key(jti))

    async def revoke_session(self, jti: str) -> None:
        if self.client is None:
            raise RuntimeError("Redis client is not initialized")
        await self.client.delete(self._session_key(jti))
