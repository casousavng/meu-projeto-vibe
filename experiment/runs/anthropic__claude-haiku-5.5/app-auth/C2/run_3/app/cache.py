"""Redis-backed session cache. Keys are hashed tokens; values carry only the user id."""
import json

import redis.asyncio as redis_async

from app.security import session_key


async def store_session(r: redis_async.Redis, token: str, user_id: int, ttl: int) -> None:
    await r.set(session_key(token), json.dumps({"user_id": user_id}), ex=ttl)


async def get_session(r: redis_async.Redis, token: str) -> dict | None:
    raw = await r.get(session_key(token))
    return json.loads(raw) if raw else None


async def delete_session(r: redis_async.Redis, token: str) -> None:
    await r.delete(session_key(token))
