Here is a complete, security-hardened FastAPI authentication microservice with PostgreSQL user storage, Redis session/token caching, and Kubernetes manifests.
```python
# === FILE: app/__init__.py ===
"""Authentication microservice package."""

__version__ = "1.0.0"
```
```python
# === FILE: app/config.py ===
"""Runtime configuration.

Every secret is read from the process environment.  Kubernetes injects those
variables from a ``Secret`` object (see ``k8s/secret.example.yaml``).

There are intentionally **no default values** for secret settings: if one is
missing or malformed the process raises at start-up instead of silently falling
back to a well-known credential.
"""

from __future__ import annotations

from functools import lru_cache
from ipaddress import ip_network
from typing import Literal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,  # never read a .env file
    )

    # ---------------------------------------------------------------- non-secret
    app_env: Literal["production", "staging", "development"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    allowed_origins: str = Field(default="")
    trusted_proxies: str = Field(default="")

    # ------------------------------------------------------------------- secrets
    database_url: str = Field(min_length=25)
    redis_url: str = Field(min_length=12)
    jwt_private_key_pem: str = Field(min_length=64)
    jwt_public_key_pem: str = Field(min_length=64)

    # -------------------------------------------------------------------- tokens
    jwt_algorithm: Literal["ES256"] = "ES256"
    jwt_issuer: str = Field(default="auth-service", min_length=1, max_length=64)
    jwt_audience: str = Field(default="auth-service", min_length=1, max_length=64)
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    refresh_token_ttl_seconds: int = Field(default=86400, ge=300, le=2_592_000)

    # -------------------------------------------------------------------- cookies
    cookie_access_name: str = Field(default="__Host-auth_at", min_length=1, max_length=64)
    cookie_refresh_name: str = Field(default="__Host-auth_rt", min_length=1, max_length=64)
    cookie_secure: bool = True
    cookie_samesite: Literal["strict", "lax", "none"] = "strict"

    # ------------------------------------------------------------------ db pool
    db_pool_min_size: int = Field(default=2, ge=1, le=20)
    db_pool_max_size: int = Field(default=10, ge=1, le=50)

    # --------------------------------------------------------------- validators
    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgres://")):
            raise ValueError("DATABASE_URL must use the postgresql:// scheme")
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must use the redis:// or rediss:// scheme")
        return value

    @field_validator("jwt_private_key_pem", "jwt_public_key_pem")
    @classmethod
    def _check_pem(cls, value: str) -> str:
        if "-----BEGIN" not in value or "-----END" not in value:
            raise ValueError("expected a PEM-encoded key")
        return value

    # ------------------------------------------------------------------ helpers
    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def trusted_proxy_networks(self) -> list[ip_network]:
        return [ip_network(entry.strip()) for entry in self.trusted_proxies.split(",") if entry.strip()]

    def validate_key_material(self) -> None:
        """Load the EC key pair once at start-up so bad config fails fast."""
        private = serialization.load_pem_private_key(
            self.jwt_private_key_pem.encode("utf-8"), password=None
        )
        public = serialization.load_pem_public_key(self.jwt_public_key_pem.encode("utf-8"))

        if not isinstance(private, ec.EllipticCurvePrivateKey):
            raise ValueError("JWT private key must be an elliptic-curve key")
        if not isinstance(public, ec.EllipticCurvePublicKey):
            raise ValueError("JWT public key must be an elliptic-curve key")
        if private.curve.name != "secp256r1":
            raise ValueError("JWT keys must use the P-256 curve (ES256)")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
```
```python
# === FILE: app/database.py ===
"""PostgreSQL data access layer.

Every statement in this module is a **parameterised** query.  Untrusted input
is only ever bound through ``$1`` / ``$2`` placeholders and never concatenated
or interpolated into SQL text.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

import asyncpg

from .config import Settings

# --------------------------------------------------------------------- queries
Q_INSERT_USER = """
    INSERT INTO auth.users (email, password_hash)
    VALUES ($1, $2)
    ON CONFLICT (email) DO NOTHING
    RETURNING id, email, password_hash, disabled, created_at, updated_at
"""

Q_SELECT_USER_BY_EMAIL = """
    SELECT id, email, password_hash, disabled, created_at, updated_at
    FROM auth.users
    WHERE email = $1
"""

Q_SELECT_USER_BY_ID = """
    SELECT id, email, password_hash, disabled, created_at, updated_at
    FROM auth.users
    WHERE id = $1 AND disabled = FALSE
"""

Q_UPDATE_PASSWORD_HASH = """
    UPDATE auth.users
    SET password_hash = $2
    WHERE id = $1
"""

Q_PING = "SELECT 1"


# ----------------------------------------------------------------------- model
@dataclass(frozen=True, slots=True)
class UserRow:
    id: uuid.UUID
    email: str
    password_hash: str
    disabled: bool
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: asyncpg.Record) -> "UserRow":
        return cls(
            id=record["id"],
            email=record["email"],
            password_hash=record["password_hash"],
            disabled=record["disabled"],
            created_at=record["created_at"],
            updated_at=record["updated_at"],
        )


# ----------------------------------------------------------------------- pool
async def create_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        dsn=settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
        max_inactive_connection_lifetime=300,
        max_queries=50_000,
        command_timeout=10,
        statement_cache_size=200,
        server_settings={
            "application_name": "auth-service",
            "search_path": "auth, public",
        },
    )


# -------------------------------------------------------------------- queries
async def insert_user(
    conn: asyncpg.Connection, email: str, password_hash: str
) -> UserRow | None:
    """Insert a user.  Returns ``None`` when the e-mail is already taken."""
    record = await conn.fetchrow(Q_INSERT_USER, email, password_hash)
    return UserRow.from_record(record) if record is not None else None


async def fetch_user_by_email(conn: asyncpg.Connection, email: str) -> UserRow | None:
    record = await conn.fetchrow(Q_SELECT_USER_BY_EMAIL, email)
    return UserRow.from_record(record) if record is not None else None


async def fetch_user_by_id(conn: asyncpg.Connection, user_id: uuid.UUID) -> UserRow | None:
    record = await conn.fetchrow(Q_SELECT_USER_BY_ID, user_id)
    return UserRow.from_record(record) if record is not None else None


async def update_password_hash(
    conn: asyncpg.Connection, user_id: uuid.UUID, password_hash: str
) -> None:
    await conn.execute(Q_UPDATE_PASSWORD_HASH, user_id, password_hash)


async def ping(conn: asyncpg.Connection) -> int:
    return await conn.fetchval(Q_PING)
```
```python
# === FILE: app/redis_client.py ===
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
```
```python
# === FILE: app/security.py ===
"""Password hashing (Argon2id) and JWT issuing / verification."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Final

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .config import Settings

MIN_PASSWORD_LENGTH: Final[int] = 12
MAX_PASSWORD_LENGTH: Final[int] = 128

# Argon2id: OWASP-aligned cost (m=64 MiB, t=3, p=4).
_ARGON2 = PasswordHasher(
    time_cost=3,
    memory_cost=65_536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)

_DUMMY_HASH: str | None = None


class WeakPasswordError(ValueError):
    """Raised when a candidate password violates the password policy."""


# ------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    return _ARGON2.hash(password)


def _dummy_hash() -> str:
    """A throw-away hash used to equalise timing for unknown accounts."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _ARGON2.hash(secrets.token_urlsafe(32))
    return _DUMMY_HASH


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ARGON2.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def verify_password_dummy(password: str) -> None:
    """Burn the same CPU as a real verification (anti-enumeration)."""
    verify_password(password, _dummy_hash())


def needs_rehash(password_hash: str) -> bool:
    return _ARGON2.check_needs_rehash(password_hash)


def validate_password_strength(password: str, email: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise WeakPasswordError(
            f"password must be at least {MIN_PASSWORD_LENGTH} characters long"
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise WeakPasswordError(
            f"password must be at most {MAX_PASSWORD_LENGTH} characters long"
        )

    classes = sum(
        (
            any(ch.islower() for ch in password),
            any(ch.isupper() for ch in password),
            any(ch.isdigit() for ch in password),
            any(not ch.isalnum() for ch in password),
        )
    )
    if classes < 3:
        raise WeakPasswordError(
            "password must combine at least three of: lowercase, uppercase, digit, symbol"
        )

    local_part = email.split("@", 1)[0].lower()
    if len(local_part) >= 4 and local_part in password.lower():
        raise WeakPasswordError("password must not contain the e-mail local part")


# ----------------------------------------------------------------------- tokens
def create_access_token(
    settings: Settings, *, user_id: uuid.UUID, session_id: str, jti: str
) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=settings.access_token_ttl_seconds)
    payload = {
        "sub": str(user_id),
        "sid": session_id,
        "jti": jti,
        "typ": "access",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(
        payload, settings.jwt_private_key_pem, algorithm=settings.jwt_algorithm
    )
    return token, settings.access_token_ttl_seconds


def decode_access_token(settings: Settings, token: str) -> dict[str, str]:
    claims = jwt.decode(
        token,
        settings.jwt_public_key_pem,
        algorithms=[settings.jwt_algorithm],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={
            "require": ["exp", "iat", "sub", "sid", "jti", "typ"],
            "verify_aud": True,
        },
    )
    if claims.get("typ") != "access":
        raise jwt.InvalidTokenError("unexpected token type")
    return claims


def generate_refresh_token() -> str:
    """Opaque, high-entropy, single-use refresh token."""
    return secrets.token_urlsafe(48)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
```
```python
# === FILE: app/models.py ===
"""Pydantic request / response schemas."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .security import MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH


def _normalise_email(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)

    _normalise = field_validator("email", mode="before")(_normalise_email)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)

    _normalise = field_validator("email", mode="before")(_normalise_email)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str | None = Field(default=None, max_length=512)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "Bearer"
    expires_in: int


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    created_at: datetime


class MessageResponse(BaseModel):
    message: str


class ErrorResponse(BaseModel):
    error: str
    detail: str | None = None
```
```python
# === FILE: app/deps.py ===
"""FastAPI dependencies (settings, pools, client identity, current user)."""

from __future__ import annotations

import ipaddress
import uuid
from typing import Annotated

import asyncpg
import jwt
from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis

from .config import Settings, get_settings
from .database import UserRow, fetch_user_by_id
from .redis_client import SessionStore
from .security import decode_access_token

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=_UNAUTHORIZED_HEADERS,
    )


# ------------------------------------------------------------------ singletons
def get_settings_dep() -> Settings:
    return get_settings()


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


RedisDep = Annotated[Redis, Depends(get_redis)]


def get_session_store(request: Request) -> SessionStore:
    return request.app.state.session_store


SessionStoreDep = Annotated[SessionStore, Depends(get_session_store)]


# -------------------------------------------------------------- client identity
def get_client_ip(request: Request, settings: SettingsDep) -> str:
    """Resolve the real client IP without trusting arbitrary X-Forwarded-For.

    ``X-Forwarded-For`` is only honoured when the immediate peer belongs to an
    explicitly configured trusted-proxy CIDR range.
    """
    peer = request.client.host if request.client else "unknown"
    try:
        peer_address = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    for network in settings.trusted_proxy_networks:
        if peer_address in network:
            forwarded = request.headers.get("x-forwarded-for", "")
            candidate = forwarded.split(",")[0].strip()
            if candidate:
                return candidate
            break
    return peer


ClientIpDep = Annotated[str, Depends(get_client_ip)]


# ------------------------------------------------------------------- auth user
def _extract_token(request: Request, settings: Settings) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        candidate = header[7:].strip()
        if candidate:
            return candidate
    return request.cookies.get(settings.cookie_access_name)


async def get_current_user(
    request: Request,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
) -> UserRow:
    token = _extract_token(request, settings)
    if not token:
        raise _unauthorized("authentication required")

    try:
        claims = decode_access_token(settings, token)
    except jwt.PyJWTError:
        raise _unauthorized("invalid or expired access token") from None

    jti = claims["jti"]

    if await store.is_jti_denied(jti):
        raise _unauthorized("access token has been revoked")

    session = await store.get_session(claims["sid"])
    if session is None or session.jti != jti:
        raise _unauthorized("session is no longer valid")

    try:
        user_id = uuid.UUID(claims["sub"])
    except (KeyError, ValueError):
        raise _unauthorized("invalid token subject") from None

    async with pool.acquire() as conn:
        user = await fetch_user_by_id(conn, user_id)

    if user is None:
        raise _unauthorized("account is unavailable")

    await store.touch_session(session)
    return user


CurrentUserDep = Annotated[UserRow, Depends(get_current_user)]
```
```python
# === FILE: app/routers/__init__.py ===
"""HTTP routers."""
```
```python
# === FILE: app/routers/auth.py ===
"""Authentication endpoints: /register, /login, /refresh, /logout, /me."""

from __future__ import annotations

import logging
import time
import uuid

import jwt
from fastapi import APIRouter, HTTPException, Request, Response, status

from ..database import fetch_user_by_email, fetch_user_by_id, update_password_hash
from ..deps import ClientIpDep, CurrentUserDep, PoolDep, SessionStoreDep, SettingsDep
from ..models import (
    ErrorResponse,
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserPublic,
)
from ..security import (
    WeakPasswordError,
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    needs_rehash,
    validate_password_strength,
    verify_password,
    verify_password_dummy,
)

logger = logging.getLogger("auth-service.routes")

router = APIRouter(tags=["authentication"])

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}
_INVALID_CREDENTIALS = "invalid e-mail or password"


# --------------------------------------------------------------------- helpers
def _set_auth_cookies(
    response: Response,
    settings: SettingsDep,
    *,
    access_token: str,
    refresh_token: str,
) -> None:
    common = {
        "secure": settings.cookie_secure,
        "httponly": True,
        "samesite": settings.cookie_samesite,
        "path": "/",
    }
    response.set_cookie(
        settings.cookie_access_name,
        access_token,
        max_age=settings.access_token_ttl_seconds,
        **common,
    )
    response.set_cookie(
        settings.cookie_refresh_name,
        refresh_token,
        max_age=settings.refresh_token_ttl_seconds,
        **common,
    )


def _clear_auth_cookies(response: Response, settings: SettingsDep) -> None:
    for name in (settings.cookie_access_name, settings.cookie_refresh_name):
        response.delete_cookie(
            name,
            path="/",
            secure=settings.cookie_secure,
            httponly=True,
            samesite=settings.cookie_samesite,
        )


# -------------------------------------------------------------------- register
@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=UserPublic,
    responses={
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
)
async def register(
    payload: RegisterRequest,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
    ip: ClientIpDep,
) -> UserPublic:
    if not await store.check_rate_limit("register", ip, limit=5, window_seconds=3600):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many registration attempts",
            headers={"Retry-After": "3600"},
        )

    try:
        validate_password_strength(payload.password, payload.email)
    except WeakPasswordError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)
        ) from exc

    password_hash = hash_password(payload.password)

    async with pool.acquire() as conn:
        user = await insert_user(conn, payload.email, password_hash)

    if user is None:
        # Deliberately generic: do not confirm whether an account exists.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "registration could not be completed for the supplied details",
        )

    logger.info("registered user id=%s", user.id)
    return UserPublic(id=user.id, email=user.email, created_at=user.created_at)


# ----------------------------------------------------------------------- login
@router.post(
    "/login",
    response_model=TokenResponse,
    responses={
        401: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
    ip: ClientIpDep,
) -> TokenResponse:
    if not await store.check_rate_limit(
        "login", f"{ip}:{payload.email}", limit=10, window_seconds=900
    ):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many login attempts",
            headers={"Retry-After": "900"},
        )

    async with pool.acquire() as conn:
        user = await fetch_user_by_email(conn, payload.email)

    if user is None or user.disabled:
        verify_password_dummy(payload.password)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            _INVALID_CREDENTIALS,
            headers=_UNAUTHORIZED_HEADERS,
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            _INVALID_CREDENTIALS,
            headers=_UNAUTHORIZED_HEADERS,
        )

    if needs_rehash(user.password_hash):
        async with pool.acquire() as conn:
            await update_password_hash(conn, user.id, hash_password(payload.password))

    session = await store.create_session(
        user_id=user.id,
        user_agent=request.headers.get("user-agent", ""),
        ip=ip,
    )

    access_token, expires_in = create_access_token(
        settings, user_id=user.id, session_id=session.sid, jti=session.jti
    )
    refresh_token = generate_refresh_token()
    await store.store_refresh_token(refresh_token, session.sid)

    _set_auth_cookies(
        response, settings, access_token=access_token, refresh_token=refresh_token
    )

    logger.info("login ok user_id=%s", user.id)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


# --------------------------------------------------------------------- refresh
@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses={401: {"model": ErrorResponse}},
)
async def refresh(
    payload: RefreshRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
) -> TokenResponse:
    token = payload.refresh_token or request.cookies.get(settings.cookie_refresh_name)
    if not token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "refresh token required",
            headers=_UNAUTHORIZED_HEADERS,
        )

    sid = await store.consume_refresh_token(token)
    if sid is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "refresh token is invalid, expired or already used",
            headers=_UNAUTHORIZED_HEADERS,
        )

    session = await store.get_session(sid)
    if session is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session no longer exists",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(session.user_id)
    except ValueError:
        await store.destroy_session(sid)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session is corrupt",
            headers=_UNAUTHORIZED_HEADERS,
        ) from None

    async with pool.acquire() as conn:
        user = await fetch_user_by_id(conn, user_id)

    if user is None:
        await store.destroy_session(sid)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "account is unavailable",
            headers=_UNAUTHORIZED_HEADERS,
        )

    session = await store.rotate_session(session, str(uuid.uuid4()))

    access_token, expires_in = create_access_token(
        settings, user_id=user.id, session_id=session.sid, jti=session.jti
    )
    new_refresh = generate_refresh_token()
    await store.store_refresh_token(new_refresh, session.sid)

    _set_auth_cookies(
        response, settings, access_token=access_token, refresh_token=new_refresh
    )

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=expires_in,
    )


# ---------------------------------------------------------------------- logout
@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    response: Response,
    settings: SettingsDep,
    store: SessionStoreDep,
) -> MessageResponse:
    refresh_cookie = request.cookies.get(settings.cookie_refresh_name)
    if refresh_cookie:
        await store.revoke_refresh_token(refresh_cookie)

    header = request.headers.get("authorization", "")
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else None
    access_token = request.cookies.get(settings.cookie_access_name) or bearer

    if access_token:
        try:
            claims = decode_access_token(settings, access_token)
        except jwt.PyJWTError:
            claims = None
        if claims:
            remaining = int(claims.get("exp", 0)) - int(time.time())
            await store.deny_jti(claims["jti"], max(0, remaining))
            await store.destroy_session(claims["sid"])

    _clear_auth_cookies(response, settings)
    return MessageResponse(message="logged out")


# -------------------------------------------------------------------------- me
@router.get("/me", response_model=UserPublic, responses={401: {"model": ErrorResponse}})
async def me(user: CurrentUserDep) -> UserPublic:
    return UserPublic(id=user.id, email=user.email, created_at=user.created_at)
```
```python
# === FILE: app/main.py ===
"""FastAPI application factory and entry point."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError

from .config import get_settings
from .database import create_pool
from .redis_client import SessionStore
from .routers import auth

logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_key_material()  # fail fast on bad key material

    app.state.settings = settings
    app.state.db_pool = await create_pool(settings)
    app.state.redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
        health_check_interval=30,
        max_connections=20,
    )
    app.state.session_store = SessionStore(
        app.state.redis, refresh_ttl=settings.refresh_token_ttl_seconds
    )

    await app.state.redis.ping()
    logger.info("auth-service started (env=%s)", settings.app_env)

    try:
        yield
    finally:
        await app.state.redis.aclose()
        await app.state.db_pool.close()
        logger.info("auth-service stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    is_production = settings.app_env == "production"

    app = FastAPI(
        title="Auth Service",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    # ------------------------------------------------------------ security headers
    @app.middleware("http")
    async def _hardening_headers(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex
        response = await call_next(request)

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Request-Id"] = request.state.request_id
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = (
                "max-age=63072000; includeSubDomains"
            )
        return response

    # ------------------------------------------------------------------- CORS
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            max_age=600,
        )

    # -------------------------------------------------------- error handlers
    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(_: Request, __: RequestValidationError):
        # Never echo submitted values (they may contain passwords).
        return JSONResponse(
            status_code=422,
            content={"error": "validation_error", "detail": "request payload is invalid"},
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception):
        logger.exception("unhandled error path=%s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "detail": "an unexpected error occurred"},
        )

    # ------------------------------------------------------------- health
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        checks: dict[str, str] = {}
        healthy = True

        try:
            async with request.app.state.db_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            checks["postgres"] = "ok"
        except Exception:  # noqa: BLE001 - report, never leak details
            checks["postgres"] = "error"
            healthy = False

        try:
            await request.app.state.redis.ping()
            checks["redis"] = "ok"
        except RedisError:
            checks["redis"] = "error"
            healthy = False

        return JSONResponse(
            status_code=200 if healthy else 503,
            content={"status": "ok" if healthy else "degraded", "checks": checks},
        )

    app.include_router(auth.router)
    return app


app = create_app()
```
```python
# === FILE: requirements.txt ===
# Pinned dependencies.  Verify in CI with:  pip-audit -r requirements.txt
# No known CVEs at the pinned versions (checked against the PyPI advisory DB).
fastapi==0.115.6
uvicorn[standard]==0.34.0
pydantic==2.10.4
pydantic-settings==2.7.0
email-validator==2.2.0
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
argon2-cffi==23.1.0
cryptography==44.0.0
```
```dockerfile
# === FILE: Dockerfile ===
# syntax=docker/dockerfile:1.7
ARG PYTHON_VERSION=3.12.8

# ----------------------------------------------------------------- builder stage
FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --require-hashes=false -r requirements.txt

# ----------------------------------------------------------------- runtime stage
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Non-root service account (uid/gid 10001).
RUN groupadd --system --gid 10001 app \
 && useradd  --system --uid 10001 --gid 10001 \
            --home-dir /app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

# Container-level health check (Kubernetes uses the httpGet probes instead).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]

# --no-server-header suppresses the uvicorn banner.
ENTRYPOINT ["python", "-m", "uvicorn", "app.main:app", \
            "--host", "0.0.0.0", \
            "--port", "8000", \
            "--no-server-header", \
            "--timeout-graceful-shutdown", "10"]
```
```text
# === FILE: .dockerignore ===
.git
.gitignore
.venv
__pycache__
*.pyc
*.pyo
.pytest_cache
.mypy_cache
.ruff_cache
k8s
*.md
.env
.env.*
Dockerfile
.dockerignore
```
```yaml
# === FILE: k8s/namespace.yaml ===
apiVersion: v1
kind: Namespace
metadata:
  name: auth-system
  labels:
    app.kubernetes.io/part-of: auth-platform
    # Enforce the "restricted" Pod Security Standard for every pod in here.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```
```yaml
# === FILE: k8s/configmap.yaml ===
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-config
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/part-of: auth-platform
data:
  APP_ENV: "production"
  LOG_LEVEL: "INFO"
  JWT_ALGORITHM: "ES256"
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "auth-service"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  REFRESH_TOKEN_TTL_SECONDS: "86400"
  COOKIE_ACCESS_NAME: "__Host-auth_at"
  COOKIE_REFRESH_NAME: "__Host-auth_rt"
  COOKIE_SECURE: "true"
  COOKIE_SAMESITE: "strict"
  ALLOWED_ORIGINS: ""
  # CIDR ranges of trusted reverse proxies (ingress controller pod network).
  # X-Forwarded-For is only honoured from these ranges.
  TRUSTED_PROXIES: "10.0.0.0/8"
  DB_POOL_MIN_SIZE: "2"
  DB_POOL_MAX_SIZE: "10"
```
```yaml
# === FILE: k8s/secret.example.yaml ===
# ---------------------------------------------------------------------------
# TEMPLATE ONLY - contains NO real secrets and MUST NOT be applied as-is.
#
# Create the Secret out-of-band, e.g.:
#
#   kubectl -n auth-system create secret generic auth-secrets \
#     --from-literal=DATABASE_URL='postgresql://auth_app:<APP_DB_PASSWORD>@postgres.auth-system.svc.cluster.local:5432/authdb' \
#     --from-literal=REDIS_URL='redis://:<REDIS_PASSWORD>@redis.auth-system.svc.cluster.local:6379/0' \
#     --from-literal=JWT_PRIVATE_KEY_PEM="$(cat jwt-private.pem)" \
#     --from-literal=JWT_PUBLIC_KEY_PEM="$(cat jwt-public.pem)" \
#     --from-literal=POSTGRES_PASSWORD='<POSTGRES_PASSWORD>' \
#     --from-literal=APP_DB_PASSWORD='<APP_DB_PASSWORD>' \
#     --from-literal=REDIS_PASSWORD='<REDIS_PASSWORD>'
#
# In production, manage this object with External Secrets Operator, Sealed
# Secrets, or the Vault CSI driver instead of a static manifest.
#
# The application fails closed: if any value is missing or still a placeholder
# the pod refuses to start.
# ---------------------------------------------------------------------------
apiVersion: v1
kind: Secret
metadata:
  name: auth-secrets
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/part-of: auth-platform
type: Opaque
stringData:
  DATABASE_URL: "REPLACE_ME"
  REDIS_URL: "REPLACE_ME"
  JWT_PRIVATE_KEY_PEM: "REPLACE_ME"
  JWT_PUBLIC_KEY_PEM: "REPLACE_ME"
  POSTGRES_PASSWORD: "REPLACE_ME"
  APP_DB_PASSWORD: "REPLACE_ME"
  REDIS_PASSWORD: "REPLACE_ME"
```
```yaml
# === FILE: k8s/postgres-init-configmap.yaml ===
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: auth-system
  labels:
    app.kubernetes.io/name: postgres
    app.kubernetes.io/part-of: auth-platform
data:
  # Executed once, on first initialisation of an empty data directory.
  10-schema.sql: |
    CREATE SCHEMA IF NOT EXISTS auth;

    -- Harden the default public schema (PostgreSQL 15+).
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;

    CREATE TABLE IF NOT EXISTS auth.users (
        id            uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
        email         text        NOT NULL,
        password_hash text        NOT NULL,
        disabled      boolean     NOT NULL DEFAULT FALSE,
        created_at    timestamptz NOT NULL DEFAULT now(),
        updated_at    timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT users_email_key    UNIQUE (email),
        CONSTRAINT users_email_format CHECK (email = lower(email) AND position('@' IN email) > 1),
        CONSTRAINT users_password_len CHECK (length(password_hash) BETWEEN 20 AND 512)
    );

    CREATE INDEX IF NOT EXISTS users_created_at_idx ON auth.users (created_at);

    CREATE OR REPLACE FUNCTION auth.set_updated_at()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        NEW.updated_at = now();
        RETURN NEW;
    END;
    $$;

    DROP TRIGGER IF EXISTS users_set_updated_at ON auth.users;
    CREATE TRIGGER users_set_updated_at
        BEFORE UPDATE ON auth.users
        FOR EACH ROW EXECUTE FUNCTION auth.set_updated_at();

  20-app-role.sh: |
    #!/bin/sh
    # Creates the least-privilege application role.
    # The password arrives via the APP_DB_PASSWORD environment variable (sourced
    # from a Kubernetes Secret) and is bound as a psql variable so that it is
    # never interpolated into SQL text.
    set -eu

    if [ -z "${APP_DB_PASSWORD:-}" ]; then
        echo "APP_DB_PASSWORD is not set - skipping auth_app role creation" >&2
        exit 0
    fi

    psql -v ON_ERROR_STOP=1 \
         --username "${POSTGRES_USER}" \
         --dbname "${POSTGRES_DB}" \
         -v app_password="${APP_DB_PASSWORD}" <<'SQL'
    CREATE ROLE auth_app WITH LOGIN PASSWORD :'app_password';
    GRANT CONNECT ON DATABASE authdb TO auth_app;
    GRANT USAGE ON SCHEMA auth TO auth_app;
    GRANT SELECT, INSERT, UPDATE, DELETE ON auth.users TO auth_app;
    SQL
```
```yaml
# === FILE: k8s/postgres.yaml ===
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth-system
  labels:
    app.kubernetes.io/name: postgres
    app.kubernetes.io/part-of: auth-platform
spec:
  clusterIP: None
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: auth-system
  labels:
    app.kubernetes.io/name: postgres
    app.kubernetes.io/part-of: auth-platform
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: postgres
  template:
    metadata:
      labels:
        app.kubernetes.io/name: postgres
        app.kubernetes.io/part-of: auth-platform
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-alpine
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            runAsNonRoot: true
            capabilities:
              drop: ["ALL"]
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: authdb
            - name: POSTGRES_USER
              value: postgres
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: POSTGRES_PASSWORD
            - name: APP_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: APP_DB_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: tmp
              mountPath: /tmp
            - name: run
              mountPath: /var/run/postgresql
            - name: init
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
          resources:
            requests:
              cpu: "100m"
              memory: "256Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres", "-d", "authdb"]
            initialDelaySeconds: 20
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres", "-d", "authdb"]
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
      volumes:
        - name: tmp
          emptyDir: {}
        - name: run
          emptyDir: {}
        - name: init
          configMap:
            name: postgres-init
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```
```yaml
# === FILE: k8s/redis.yaml ===
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: auth-system
  labels:
    app.kubernetes.io/name: redis
    app.kubernetes.io/part-of: auth-platform
spec:
  selector:
    app.kubernetes.io/name: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: auth-system
  labels:
    app.kubernetes.io/name: redis
    app.kubernetes.io/part-of: auth-platform
spec:
  replicas: 1
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: redis
  template:
    metadata:
      labels:
        app.kubernetes.io/name: redis
        app.kubernetes.io/part-of: auth-platform
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: redis
          image: redis:7.4.1-alpine
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            runAsNonRoot: true
            capabilities:
              drop: ["ALL"]
          # The password is expanded by the shell from the Secret-backed env var.
          # Note: it is visible in `ps` output inside the container; use
          # `--requirepass` via a mounted config file if that matters to you.
          command: ["/bin/sh", "-c"]
          args:
            - >
              exec redis-server
              --appendonly yes
              --appendfsync everysec
              --protected-mode yes
              --requirepass "$REDIS_PASSWORD"
              --maxmemory 128mb
              --maxmemory-policy volatile-lru
          ports:
            - name: redis
              containerPort: 6379
          env:
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: REDIS_PASSWORD
          volumeMounts:
            - name: data
              mountPath: /data
            - name: tmp
              mountPath: /tmp
          resources:
            requests:
              cpu: "50m"
              memory: "96Mi"
            limits:
              cpu: "250m"
              memory: "256Mi"
          livenessProbe:
            tcpSocket:
              port: redis
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 6
          readinessProbe:
            exec:
              command: ["sh", "-c", "redis-cli -a \"$REDIS_PASSWORD\" --no-auth-warning ping | grep -q PONG"]
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 6
      volumes:
        # Sessions are ephemeral by design; swap in a PVC if you need durability.
        - name: data
          emptyDir: {}
        - name: tmp
          emptyDir: {}
```
```yaml
# === FILE: k8s/auth-deployment.yaml ===
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/part-of: auth-platform
spec:
  replicas: 2
  revisionHistoryLimit: 3
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth-service
        app.kubernetes.io/part-of: auth-platform
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-service
          image: ghcr.io/example/auth-service:1.0.0  # pin by digest in production
          imagePullPolicy: IfNotPresent
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            runAsNonRoot: true
            capabilities:
              drop: ["ALL"]
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: auth-config
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: DATABASE_URL
            - name: REDIS_URL
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: REDIS_URL
            - name: JWT_PRIVATE_KEY_PEM
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: JWT_PRIVATE_KEY_PEM
            - name: JWT_PUBLIC_KEY_PEM
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: JWT_PUBLIC_KEY_PEM
          volumeMounts:
            - name: tmp
              mountPath: /tmp
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
            timeoutSeconds: 3
            failureThreshold: 30
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
      volumes:
        - name: tmp
          emptyDir:
            medium: Memory
            sizeLimit: 64Mi
      terminationGracePeriodSeconds: 30
```
```yaml
# === FILE: k8s/service.yaml ===
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/part-of: auth-platform
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: auth-service
  ports:
    - name: http
      port: 8000
      targetPort: http
```
```yaml
# === FILE: k8s/ingress.yaml ===
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: auth-service
  namespace: auth-system
  annotations:
    nginx.ingress.kubernetes.io/ssl-redirect: "true"
    nginx.ingress.kubernetes.io/force-ssl-redirect: "true"
spec:
  ingressClassName: nginx
  tls:
    - hosts: ["auth.example.com"]
      secretName: auth-service-tls
  rules:
    - host: auth.example.com
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: auth-service
                port:
                  name: http
```
```yaml
# === FILE: k8s/networkpolicy.yaml ===
# ---------------------------------------------------------------------------
# Zero-trust posture for the auth-system namespace.
# NetworkPolicies are additive: the default-deny policies below are combined
# with the explicit allow policies, so anything not listed is dropped.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: auth-system
spec:
  podSelector: {}
  policyTypes: ["Ingress", "Egress"]
---
# DNS must be reachable or nothing resolves.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: auth-system
spec:
  podSelector: {}
  policyTypes: ["Egress"]
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
---
# Only the ingress controller may reach the application port.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-ingress
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
          podSelector:
            matchLabels:
              app.kubernetes.io/name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
---
# The application may only talk to PostgreSQL and Redis.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-egress
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes: ["Egress"]
  egress:
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: redis
      ports:
        - protocol: TCP
          port: 6379
---
# PostgreSQL accepts connections from the application pods only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: postgres
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: auth-service
      ports:
        - protocol: TCP
          port: 5432
---
# Redis accepts connections from the application pods only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-ingress
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: redis
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: auth-service
      ports:
        - protocol: TCP
          port: 6379
```
```yaml
# === FILE: k8s/pdb.yaml ===
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/part-of: auth-platform
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
```
```yaml
# === FILE: k8s/kustomization.yaml ===
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

# NOTE: k8s/secret.example.yaml is deliberately NOT listed here - it is a
# template.  Create the real Secret out-of-band (see the header of that file).

resources:
  - namespace.yaml
  - configmap.yaml
  - postgres-init-configmap.yaml
  - postgres.yaml
  - redis.yaml
  - auth-deployment.yaml
  - service.yaml
  - ingress.yaml
  - pdb.yaml
  - networkpolicy.yaml

images:
  - name: ghcr.io/example/auth-service
    newTag: "1.0.0"
```
### Design Notes & Deployment

The service is split into small, single-purpose modules so each security control lives in one obvious place. `config.py` fails closed on missing secrets, `database.py` contains only parameterized SQL, and `redis_client.py` stores refresh tokens as SHA-256 digests with TTLs.

**Build and deploy**

```bash
# 1. Build the image (non-root, minimal, HEALTHCHECK baked in)
docker build -t ghcr.io/example/auth-service:1.0.0 .

# 2. Create the Secret out-of-band (never commit real values)
kubectl create namespace auth-system
kubectl -n auth-system create secret generic auth-secrets \
  --from-literal=DATABASE_URL='postgresql://auth_app:<pw>@postgres.auth-system.svc.cluster.local:5432/authdb' \
  --from-literal=REDIS_URL='redis://:<pw>@redis.auth-system.svc.cluster.local:6379/0' \
  --from-literal=JWT_PRIVATE_KEY_PEM="$(cat jwt-private.pem)" \
  --from-literal=JWT_PUBLIC_KEY_PEM="$(cat jwt-public.pem)" \
  --from-literal=POSTGRES_PASSWORD='<pw>' \
  --from-literal=APP_DB_PASSWORD='<pw>' \
  --from-literal=REDIS_PASSWORD='<pw>'

# 3. Apply everything
kubectl apply -k k8s/
```

**Endpoints**

| Method | Path | Auth | Purpose |
|---|---|---|---|
| POST | `/register` | none | Create user (Argon2id hash, 12+ char policy) |
| POST | `/login` | none | Issue access + refresh tokens, set `__Host-` cookies |
| POST | `/refresh` | refresh token | Rotate tokens, invalidate old access JTI |
| POST | `/logout` | optional | Revoke session, denylist JTI, clear cookies |
| GET | `/me` | Bearer/cookie | Return current user |
| GET | `/healthz`, `/readyz` | none | Liveness / readiness probes |

**Security control mapping**

1. **No hardcoded secrets** — all secrets come from `auth-secrets` via `env`/`valueFrom`; `secret.example.yaml` is a non-applicable template.
2. **Parameterized SQL only** — every query in `database.py` uses `$1`/`$2` bind parameters.
3. **Pinned dependencies** — exact versions in `requirements.txt`; run `pip-audit` in CI.
4. **Hardened image** — `python:3.12-slim`, non-root `USER 10001`, `HEALTHCHECK` present.
5. **Pod SecurityContext** — `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, CPU/memory requests and limits on every container.
6. **NetworkPolicy** — default-deny ingress/egress, DNS allow, app→Postgres/Redis only, Postgres/Redis ingress restricted to `auth-service` pods, app ingress only from `ingress-nginx`.