"""Redis-backed session store, refresh-token cache and rate limiter.

All keys carry a TTL, so a crashed pod cannot leave orphaned credentials
behind.  Refresh tokens are stored as SHA-256 digests, never in clear text.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from redis.asyncio import Redis

SESSION_PREFIX = "auth:session:"
REFRESH_PREFIX = "auth:refresh:"
DENY_PREFIX = "auth:deny:"
RATELIMIT_PREFIX = "auth:rl:"

# Fixed-window counter, executed atomically on the Redis server.
_RATE_LIMIT_SCRIPT = """
local current = redis.call('INCR', KEYS[1])
if current == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


def _fingerprint(value: str) -> str:
    """One-way digest used for PII-free cache keys."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class Session:
    sid: str
    user_id: str
    jti: str
    created_at: float
    last_seen_at: float
    user_agent_hash: str
    ip_hash: str

    def to_json(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "Session":
        return cls(**json.loads(raw))


class SessionStore:
    def __init__(self, client: Redis, *, refresh_ttl: int) -> None:
        self._client = client
        self._refresh_ttl = refresh_ttl
        self._rate_limit = client.register_script(_RATE_LIMIT_SCRIPT)

    # ------------------------------------------------------------------ session
    async def create_session(
        self, *, user_id: uuid.UUID, user_agent: str, ip: str
    ) -> Session:
        now = time.time()
        session = Session(
            sid=secrets.token_urlsafe(32),
            user_id=str(user_id),
            jti=str(uuid.uuid4()),
            created_at=now,
            last_seen_at=now,
            user_agent_hash=_fingerprint(user_agent or ""),
            ip_hash=_fingerprint(ip or ""),
        )
        await self._client.set(
            f"{SESSION_PREFIX}{session.sid}", session.to_json(), ex=self._refresh_ttl
        )
        return session

    async def get_session(self, sid: str) -> Session | None:
        raw = await self._client.get(f"{SESSION_PREFIX}{sid}")
        return Session.from_json(raw) if raw else None

    async def touch_session(self, session: Session) -> None:
        session.last_seen_at = time.time()
        await self._client.set(
            f"{SESSION_PREFIX}{session.sid}",
            session.to_json(),
            ex=self._refresh_ttl,
            xx=True,
        )

    async def rotate_session(self, session: Session, new_jti: str) -> Session:
        """Invalidate every access token previously issued for this session."""
        session.jti = new_jti
        session.last_seen_at = time.time()
        await self._client.set(
            f"{SESSION_PREFIX}{session.sid}", session.to_json(), ex=self._refresh_ttl
        )
        return session

    async def destroy_session(self, sid: str) -> None:
        await self._client.delete(f"{SESSION_PREFIX}{sid}")

    # ---------------------------------------------------------- refresh tokens
    async def store_refresh_token(self, token: str, sid: str) -> None:
        await self._client.set(
            f"{REFRESH_PREFIX}{_token_digest(token)}", sid, ex=self._refresh_ttl
        )

    async def consume_refresh_token(self, token: str) -> str | None:
        """Single-use: atomically fetch and delete the refresh token."""
        return await self._client.getdel(f"{REFRESH_PREFIX}{_token_digest(token)}")

    async def revoke_refresh_token(self, token: str) -> None:
        await self._client.delete(f"{REFRESH_PREFIX}{_token_digest(token)}")

    # ------------------------------------------------------------- denylist
    async def deny_jti(self, jti: str, ttl_seconds: int) -> None:
        if ttl_seconds > 0:
            await self._client.set(f"{DENY_PREFIX}{jti}", "1", ex=ttl_seconds)

    async def is_jti_denied(self, jti: str) -> bool:
        return bool(await self._client.exists(f"{DENY_PREFIX}{jti}"))

    # ------------------------------------------------------------ rate limit
    async def check_rate_limit(
        self, bucket: str, identity: str, *, limit: int, window_seconds: int
    ) -> bool:
        key = f"{RATELIMIT_PREFIX}{bucket}:{_fingerprint(identity)}"
        current: Any = await self._rate_limit(keys=[key], args=[window_seconds])
        return int(current) <= limit
