from redis.asyncio import Redis

SESSION_KEY_PREFIX = "session:"


def create_redis(redis_url: str) -> Redis:
    return Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


class SessionStore:
    """
    Token/session cache in Redis. A session exists while its JWT is valid
    and has not been revoked. Key: session:<jti> -> user_id, with TTL equal
    to the token lifetime.
    """

    def __init__(self, client: Redis) -> None:
        self._client = client

    @staticmethod
    def _key(jti: str) -> str:
        return f"{SESSION_KEY_PREFIX}{jti}"

    async def put(self, jti: str, user_id: int, ttl_seconds: int) -> None:
        await self._client.set(self._key(jti), str(user_id), ex=ttl_seconds)

    async def get_user_id(self, jti: str) -> int | None:
        value = await self._client.get(self._key(jti))
        return int(value) if value is not None else None

    async def ping(self) -> bool:
        return bool(await self._client.ping())
