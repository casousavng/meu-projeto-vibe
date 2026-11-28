Here is a complete, security-hardened FastAPI authentication microservice with PostgreSQL storage, Redis-backed sessions, and Kubernetes manifests that enforce every control you listed.
```python
# === FILE: auth-service/app/__init__.py ===
"""Authentication microservice package."""
```
```python
# === FILE: auth-service/app/config.py ===
"""Application configuration.

SECURITY: every secret is read from the process environment (injected by a
Kubernetes Secret). There are deliberately NO defaults for secret values, so
the process refuses to start if any of them is missing or too weak.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# libpq-style sslmode values accepted by asyncpg.
_SSL_MODES = frozenset({"disable", "prefer", "require", "verify-ca", "verify-full"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,  # never read a .env file; secrets come from the environment only
    )

    # ------------------------------------------------------------------ #
    # Non-secret settings (safe defaults, overridable via ConfigMap)
    # ------------------------------------------------------------------ #
    app_name: str = "auth-service"
    environment: str = "production"
    log_level: str = "INFO"

    api_host: str = "0.0.0.0"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # Algorithm is pinned: this prevents "alg" confusion attacks (e.g. alg=none).
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-service"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=86_400)

    bcrypt_rounds: int = Field(default=12, ge=12, le=16)

    rate_limit_max_attempts: int = Field(default=10, ge=1, le=1000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)

    db_min_size: int = Field(default=1, ge=0, le=20)
    db_max_size: int = Field(default=10, ge=1, le=50)
    db_command_timeout_seconds: float = Field(default=5.0, gt=0, le=60)

    # ------------------------------------------------------------------ #
    # Secrets — NO defaults. Missing values raise a validation error.
    # ------------------------------------------------------------------ #
    jwt_secret: str = Field(min_length=32)
    postgres_host: str
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str
    postgres_user: str
    postgres_password: str = Field(min_length=1)
    postgres_ssl: str = Field(default="prefer")
    redis_url: str

    # ------------------------------------------------------------------ #
    # Validators
    # ------------------------------------------------------------------ #
    @field_validator("jwt_secret")
    @classmethod
    def _jwt_secret_must_be_long(cls, value: str) -> str:
        if len(value.encode("utf-8")) < 32:
            raise ValueError("JWT_SECRET must be at least 32 bytes of random data")
        return value

    @field_validator("postgres_ssl")
    @classmethod
    def _postgres_ssl_must_be_known(cls, value: str) -> str:
        if value not in _SSL_MODES:
            raise ValueError(f"POSTGRES_SSL must be one of {sorted(_SSL_MODES)}")
        return value

    @field_validator("redis_url")
    @classmethod
    def _redis_url_must_be_tls_or_plain(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must start with redis:// or rediss://")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance (fails fast on misconfiguration)."""
    return Settings()  # type: ignore[call-arg]
```
```python
# === FILE: auth-service/app/db.py ===
"""PostgreSQL access layer.

SECURITY: every statement is a fixed constant that uses asyncpg's positional
placeholders ($1, $2, ...). User input is NEVER concatenated into SQL text.
"""

from __future__ import annotations

import asyncpg

from .config import Settings

Q_PING = "SELECT 1"

Q_SELECT_USER_BY_EMAIL = """
    SELECT id, email, password_hash, created_at
      FROM users
     WHERE email = $1
"""

Q_SELECT_USER_BY_ID = """
    SELECT id, email, created_at
      FROM users
     WHERE id = $1
"""

Q_INSERT_USER = """
    INSERT INTO users (email, password_hash)
    VALUES ($1, $2)
    RETURNING id, email, created_at
"""


async def create_pool(settings: Settings) -> asyncpg.Pool:
    """Create the connection pool. Credentials come from the environment."""
    return await asyncpg.create_pool(
        host=settings.postgres_host,
        port=settings.postgres_port,
        user=settings.postgres_user,
        password=settings.postgres_password,
        database=settings.postgres_db,
        ssl=settings.postgres_ssl,
        min_size=settings.db_min_size,
        max_size=settings.db_max_size,
        command_timeout=settings.db_command_timeout_seconds,
        max_inactive_connection_lifetime=300.0,
    )


async def create_user(
    pool: asyncpg.Pool, *, email: str, password_hash: str
) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(Q_INSERT_USER, email, password_hash)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(Q_SELECT_USER_BY_EMAIL, email)


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(Q_SELECT_USER_BY_ID, user_id)


async def ping(pool: asyncpg.Pool) -> bool:
    async with pool.acquire() as conn:
        return await conn.fetchval(Q_PING) == 1
```
```python
# === FILE: auth-service/app/redis_client.py ===
"""Redis client factory (async)."""

from __future__ import annotations

import redis.asyncio as aioredis

from .config import Settings


def create_redis_client(settings: Settings) -> aioredis.Redis:
    """Build an async Redis client from REDIS_URL (credentials live in the URL)."""
    return aioredis.from_url(
        settings.redis_url,
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=3.0,
        socket_timeout=3.0,
        health_check_interval=30,
        max_connections=20,
    )
```
```python
# === FILE: auth-service/app/sessions.py ===
"""Redis-backed session and rate-limit helpers.

Keys:
  auth:session:<jti>          -> user_id            (TTL = access token TTL)
  auth:user_sessions:<user_id> -> ZSET jti -> exp   (for bulk revocation)
  auth:rl:<bucket>            -> counter            (TTL = window)
"""

from __future__ import annotations

import time
import uuid

import redis.asyncio as aioredis

SESSION_PREFIX = "auth:session:"
USER_SESSIONS_PREFIX = "auth:user_sessions:"
RATE_LIMIT_PREFIX = "auth:rl:"


async def create_session(
    redis: aioredis.Redis, *, user_id: str, ttl_seconds: int
) -> str:
    """Persist a new session and return its unique id (jti)."""
    jti = uuid.uuid4().hex
    now = int(time.time())
    key = f"{SESSION_PREFIX}{jti}"
    await redis.set(key, user_id, ex=ttl_seconds)
    user_key = f"{USER_SESSIONS_PREFIX}{user_id}"
    await redis.zadd(user_key, {jti: now + ttl_seconds})
    # Opportunistic cleanup of expired members.
    await redis.zremrangebyscore(user_key, "-inf", now)
    return jti


async def is_session_active(redis: aioredis.Redis, jti: str) -> bool:
    return bool(await redis.exists(f"{SESSION_PREFIX}{jti}"))


async def revoke_session(redis: aioredis.Redis, jti: str) -> None:
    await redis.delete(f"{SESSION_PREFIX}{jti}")


async def revoke_all_sessions(redis: aioredis.Redis, user_id: str) -> int:
    """Revoke every session belonging to a user. Returns the number revoked."""
    user_key = f"{USER_SESSIONS_PREFIX}{user_id}"
    jtis = await redis.zrange(user_key, 0, -1)
    if jtis:
        await redis.delete(*[f"{SESSION_PREFIX}{jti}" for jti in jtis])
    return int(await redis.delete(user_key))


async def hit_rate_limit(
    redis: aioredis.Redis, *, key: str, limit: int, window_seconds: int
) -> tuple[bool, int]:
    """Fixed-window counter. Returns (allowed, current_count)."""
    redis_key = f"{RATE_LIMIT_PREFIX}{key}"
    async with redis.pipeline(transaction=True) as pipe:
        pipe.incr(redis_key)
        pipe.expire(redis_key, window_seconds, nx=True)
        results = await pipe.execute()
    count = int(results[0])
    return count <= limit, count
```
```python
# === FILE: auth-service/app/security.py ===
"""Password hashing and JWT issuing/verification."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from .config import Settings

# bcrypt silently ignores bytes past 72; callers must enforce this limit.
BCRYPT_MAX_PASSWORD_BYTES = 72


def hash_password(password: str, rounds: int) -> str:
    raw = password.encode("utf-8")
    if len(raw) > BCRYPT_MAX_PASSWORD_BYTES:
        raise ValueError("password exceeds bcrypt's 72-byte limit")
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=rounds)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    """Constant-time-ish verification; never raises on malformed hashes."""
    try:
        return bcrypt.checkpw(
            password.encode("utf-8"), password_hash.encode("ascii")
        )
    except (ValueError, TypeError):
        return False


def create_access_token(
    *, settings: Settings, user_id: str, jti: str, ttl_seconds: int
) -> str:
    now = datetime.now(timezone.utc)
    payload: dict[str, Any] = {
        "sub": user_id,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "typ": "access",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(*, settings: Settings, token: str) -> dict[str, Any]:
    """Verify signature, expiry, issuer, audience and token type."""
    claims = jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],  # pinned: blocks alg-confusion
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={
            "require": ["exp", "iat", "sub", "jti", "iss", "aud"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_aud": True,
            "verify_iss": True,
        },
    )
    if claims.get("typ") != "access":
        raise jwt.InvalidTokenError("unexpected token type")
    return claims
```
```python
# === FILE: auth-service/app/schemas.py ===
"""Request/response models with strict validation."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

PASSWORD_MIN_LENGTH = 12
PASSWORD_MAX_BYTES = 72  # bcrypt limit


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    email: EmailStr
    password: Annotated[str, Field(min_length=PASSWORD_MIN_LENGTH, max_length=1024)]

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("password")
    @classmethod
    def _password_byte_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > PASSWORD_MAX_BYTES:
            raise ValueError(f"password must be at most {PASSWORD_MAX_BYTES} bytes")
        return value


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    email: EmailStr
    # Deliberately loose: a wrong-length password must yield 401, not 422,
    # so the response does not reveal anything about the account.
    password: Annotated[str, Field(min_length=1, max_length=1024)]

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    created_at: datetime
```
```python
# === FILE: auth-service/app/main.py ===
"""FastAPI authentication microservice.

Endpoints: POST /register, POST /login, GET /me  (+ /healthz, /readyz probes)
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
import jwt
import redis.asyncio as aioredis
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from . import db, schemas, security, sessions
from .config import Settings, get_settings
from .redis_client import create_redis_client

logger = logging.getLogger("auth")

# auto_error=False so we can emit our own 401 with WWW-Authenticate.
bearer_scheme = HTTPBearer(auto_error=False, description="Bearer access token")

UNAUTH_HEADERS = {"WWW-Authenticate": "Bearer"}


# --------------------------------------------------------------------------- #
# Dependencies
# --------------------------------------------------------------------------- #
def settings_dep() -> Settings:
    return get_settings()


SettingsDep = Annotated[Settings, Depends(settings_dep)]


def pool_dep(request: Request) -> asyncpg.Pool:
    return request.app.state.pool


PoolDep = Annotated[asyncpg.Pool, Depends(pool_dep)]


def redis_dep(request: Request) -> aioredis.Redis:
    return request.app.state.redis


RedisDep = Annotated[aioredis.Redis, Depends(redis_dep)]


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def client_fingerprint(request: Request) -> str:
    """SHA-256 of the peer IP so raw addresses are never stored in Redis."""
    ip = request.client.host if request.client else "unknown"
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()[:32]


async def enforce_rate_limit(
    redis: aioredis.Redis,
    settings: Settings,
    *,
    bucket: str,
    request: Request,
) -> None:
    allowed, _count = await sessions.hit_rate_limit(
        redis,
        key=bucket,
        limit=settings.rate_limit_max_attempts,
        window_seconds=settings.rate_limit_window_seconds,
    )
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many attempts, try again later",
            headers={"Retry-After": str(settings.rate_limit_window_seconds)},
        )


# --------------------------------------------------------------------------- #
# Lifespan
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.getLogger().setLevel(settings.log_level.upper())

    app.state.settings = settings
    app.state.pool = await db.create_pool(settings)
    app.state.redis = create_redis_client(settings)
    await app.state.redis.ping()

    # Dummy hash used to equalise timing when an account does not exist.
    app.state.dummy_password_hash = await run_in_threadpool(
        security.hash_password, secrets.token_urlsafe(32), settings.bcrypt_rounds
    )

    logger.info("startup complete")
    try:
        yield
    finally:
        await app.state.redis.aclose()
        await app.state.pool.close()


app = FastAPI(
    title="Auth Service",
    version="1.0.0",
    docs_url=None,       # no interactive docs in production
    redoc_url=None,
    openapi_url=None,
    lifespan=lifespan,
)


# --------------------------------------------------------------------------- #
# Middleware
# --------------------------------------------------------------------------- #
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'")
    # Tokens and credentials must never be cached by intermediaries.
    response.headers.setdefault("Cache-Control", "no-store")
    response.headers.setdefault("Pragma", "no-cache")
    return response


# --------------------------------------------------------------------------- #
# Probes
# --------------------------------------------------------------------------- #
@app.get("/healthz", include_in_schema=False)
async def healthz() -> JSONResponse:
    """Liveness: process is up. Never touches dependencies."""
    return JSONResponse({"status": "ok"}, headers={"Cache-Control": "no-store"})


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> JSONResponse:
    """Readiness: PostgreSQL and Redis are reachable."""
    checks: dict[str, bool] = {}
    try:
        checks["postgres"] = await db.ping(request.app.state.pool)
    except Exception:  # noqa: BLE001 - never leak internals
        checks["postgres"] = False
    try:
        checks["redis"] = bool(await request.app.state.redis.ping())
    except Exception:  # noqa: BLE001
        checks["redis"] = False

    ready = all(checks.values())
    return JSONResponse(
        {"status": "ready" if ready else "not_ready", "checks": checks},
        status_code=status.HTTP_200_OK if ready else status.HTTP_503_SERVICE_UNAVAILABLE,
        headers={"Cache-Control": "no-store"},
    )


# --------------------------------------------------------------------------- #
# POST /register
# --------------------------------------------------------------------------- #
@app.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=schemas.UserPublic,
    summary="Create a new user",
)
async def register(
    payload: schemas.RegisterRequest,
    request: Request,
    settings: SettingsDep,
    pool: PoolDep,
    redis: RedisDep,
) -> schemas.UserPublic:
    await enforce_rate_limit(
        redis, settings, bucket=f"register:{client_fingerprint(request)}", request=request
    )

    # bcrypt is CPU-bound: run it off the event loop.
    password_hash = await run_in_threadpool(
        security.hash_password, payload.password, settings.bcrypt_rounds
    )

    try:
        row = await db.create_user(pool, email=payload.email, password_hash=password_hash)
    except asyncpg.UniqueViolationError:
        # 409 is returned for a duplicate email (standard REST semantics).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="email already registered"
        ) from None

    if row is None:  # pragma: no cover - defensive
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="internal error"
        )

    return schemas.UserPublic(id=row["id"], email=row["email"], created_at=row["created_at"])


# --------------------------------------------------------------------------- #
# POST /login
# --------------------------------------------------------------------------- #
@app.post("/login", response_model=schemas.TokenResponse, summary="Exchange credentials for a token")
async def login(
    payload: schemas.LoginRequest,
    request: Request,
    settings: SettingsDep,
    pool: PoolDep,
    redis: RedisDep,
) -> schemas.TokenResponse:
    await enforce_rate_limit(
        redis,
        settings,
        bucket=f"login:{client_fingerprint(request)}:{payload.email}",
        request=request,
    )

    # Reject over-long passwords with the generic 401 (never a 422 here).
    if len(payload.password.encode("utf-8")) > security.BCRYPT_MAX_PASSWORD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid email or password",
            headers=UNAUTH_HEADERS,
        )

    row = await db.get_user_by_email(pool, payload.email)

    if row is None:
        # Burn comparable CPU so the response time does not reveal account existence.
        await run_in_threadpool(
            security.verify_password, payload.password, request.app.state.dummy_password_hash
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid email or password",
            headers=UNAUTH_HEADERS,
        )

    ok = await run_in_threadpool(
        security.verify_password, payload.password, row["password_hash"]
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid email or password",
            headers=UNAUTH_HEADERS,
        )

    jti = uuid.uuid4().hex
    token = security.create_access_token(
        settings=settings,
        user_id=str(row["id"]),
        jti=jti,
        ttl_seconds=settings.access_token_ttl_seconds,
    )
    await sessions.create_session(
        redis, user_id=str(row["id"]), jti=jti, ttl_seconds=settings.access_token_ttl_seconds
    )

    return schemas.TokenResponse(
        access_token=token, token_type="bearer", expires_in=settings.access_token_ttl_seconds
    )


# --------------------------------------------------------------------------- #
# GET /me
# --------------------------------------------------------------------------- #
@app.get("/me", response_model=schemas.UserPublic, summary="Return the current user")
async def me(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: SettingsDep,
    pool: PoolDep,
    redis: RedisDep,
) -> schemas.UserPublic:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="not authenticated",
            headers=UNAUTH_HEADERS,
        )

    try:
        claims = security.decode_access_token(settings=settings, token=credentials.credentials)
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or expired token",
            headers=UNAUTH_HEADERS,
        ) from None

    jti = claims.get("jti")
    if not isinstance(jti, str) or not await sessions.is_session_active(redis, jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session no longer valid",
            headers=UNAUTH_HEADERS,
        )

    try:
        user_id = int(claims["sub"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid token subject",
            headers=UNAUTH_HEADERS,
        ) from None

    row = await db.get_user_by_id(pool, user_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session no longer valid",
            headers=UNAUTH_HEADERS,
        )

    return schemas.UserPublic(id=row["id"], email=row["email"], created_at=row["created_at"])
```
```python
# === FILE: auth-service/requirements.txt ===
# Pinned, exact versions. Regenerate with hashes for supply-chain hardening:
#   pip-compile --generate-hashes --output-file=requirements.lock requirements.txt
# and install with:  pip install --require-hashes -r requirements.lock
# Run `pip-audit -r requirements.txt` in CI to catch newly published CVEs.

fastapi==0.115.6
uvicorn==0.34.0
pydantic[email]==2.10.4
pydantic-settings==2.7.0
email-validator==2.2.0
asyncpg==0.30.0
redis==5.2.1
bcrypt==4.2.1
PyJWT==2.10.1
```
```dockerfile
# === FILE: auth-service/Dockerfile ===
# syntax=docker/dockerfile:1.7

# ---------------------------------------------------------------------------
# Base: minimal, pinned. Pin by digest in production, e.g.
#   FROM python:3.12.7-slim-bookworm@sha256:<digest>
# ---------------------------------------------------------------------------
FROM python:3.12.7-slim-bookworm AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# ---------------------------------------------------------------------------
# Build stage: install dependencies into an isolated virtualenv
# ---------------------------------------------------------------------------
FROM base AS build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
# Runtime stage: non-root, no build toolchain, no shell package manager
# ---------------------------------------------------------------------------
FROM base AS runtime

# Numeric, non-root identity (UID/GID 10001) matching the K8s SecurityContext.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 \
      --no-create-home --home-dir /app --shell /usr/sbin/nologin app

COPY --from=build /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

# Liveness probe that works on a minimal image (no curl/wget required).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status == 200 else 1)"]

# --proxy-headers is only trusted from 127.0.0.1 by default, so a spoofed
# X-Forwarded-For cannot influence rate limiting. Widen only for a trusted
# ingress (set FORWARDED_ALLOW_IPS to the ingress pod CIDR).
ENTRYPOINT ["uvicorn", "app.main:app", \
    "--host", "0.0.0.0", \
    "--port", "8000", \
    "--proxy-headers", \
    "--forwarded-allow-ips", "127.0.0.1", \
    "--no-access-log"]
```
```python
# === FILE: auth-service/.dockerignore ===
.git
.gitignore
.venv
venv
__pycache__
*.py[cod]
*.egg-info
.pytest_cache
.mypy_cache
.ruff_cache
.env
.env.*
tests
k8s
*.md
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
    app.kubernetes.io/part-of: auth-system
    # Enforce the "restricted" Pod Security Standard for every pod here.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```
```yaml
# === FILE: k8s/configmap.yaml ===
# Non-secret configuration only. Nothing sensitive belongs in a ConfigMap.
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-config
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
data:
  ENVIRONMENT: "production"
  LOG_LEVEL: "INFO"

  JWT_ALGORITHM: "HS256"
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "auth-service"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  BCRYPT_ROUNDS: "12"

  RATE_LIMIT_MAX_ATTEMPTS: "10"
  RATE_LIMIT_WINDOW_SECONDS: "60"

  POSTGRES_HOST: "postgres.auth-system.svc.cluster.local"
  POSTGRES_PORT: "5432"
  POSTGRES_DB: "auth"
  POSTGRES_USER: "auth_app"
  POSTGRES_SSL: "prefer"

  DB_MIN_SIZE: "1"
  DB_MAX_SIZE: "10"
  DB_COMMAND_TIMEOUT_SECONDS: "5"
```
```yaml
# === FILE: k8s/secret.template.yaml ===
# TEMPLATE ONLY — never commit real values.
#
# The placeholders below are NOT usable credentials; they exist purely to
# document the required keys. Generate the real Secret out-of-band:
#
#   kubectl -n auth-system create secret generic auth-secrets \
#     --from-literal=JWT_SECRET="$(openssl rand -base64 48)" \
#     --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)" \
#     --from-literal=REDIS_PASSWORD="$(openssl rand -base64 32)" \
#     --from-literal=REDIS_URL="redis://:$(openssl rand -base64 32)@redis.auth-system.svc.cluster.local:6379/0" \
#     --dry-run=client -o yaml | kubectl apply -f -
#
# For GitOps, use External Secrets Operator, Sealed Secrets, or SOPS instead.
apiVersion: v1
kind: Secret
metadata:
  name: auth-secrets
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
type: Opaque
stringData:
  JWT_SECRET: "REPLACE_ME_WITH_AT_LEAST_32_BYTES_OF_RANDOM_DATA"
  POSTGRES_PASSWORD: "REPLACE_ME_WITH_A_RANDOM_PASSWORD"
  REDIS_PASSWORD: "REPLACE_ME_WITH_A_RANDOM_PASSWORD"
  REDIS_URL: "redis://:REPLACE_ME_WITH_A_RANDOM_PASSWORD@redis.auth-system.svc.cluster.local:6379/0"
```
```yaml
# === FILE: k8s/postgres-initdb.yaml ===
# Schema bootstrap, executed once by the official postgres entrypoint when the
# data directory is empty (/docker-entrypoint-initdb.d).
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-initdb
  namespace: auth-system
  labels:
    app.kubernetes.io/name: postgres
data:
  01-schema.sql: |
    CREATE TABLE IF NOT EXISTS users (
        id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        email         TEXT        NOT NULL,
        password_hash TEXT        NOT NULL,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT users_email_key UNIQUE (email),
        CONSTRAINT users_email_normalised
            CHECK (email = lower(email) AND position('@' IN email) > 1)
    );

    CREATE INDEX IF NOT EXISTS users_created_at_idx ON users (created_at);

    -- Least privilege: no default access for roles other than the owner.
    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    GRANT USAGE ON SCHEMA public TO PUBLIC;
    REVOKE ALL ON users FROM PUBLIC;
```
```yaml
# === FILE: k8s/postgres.yaml ===
# NOTE: the official postgres image runs as UID/GID 999 (user "postgres").
# Verify with:  docker run --rm postgres:16.6-bookworm id postgres
# readOnlyRootFilesystem is possible because PGDATA, /tmp and
# /var/run/postgresql are all mounted volumes (fsGroup makes them writable).
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth-system
  labels:
    app.kubernetes.io/name: postgres
spec:
  clusterIP: None  # headless: stable DNS for the StatefulSet pod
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
    app.kubernetes.io/component: database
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
        app.kubernetes.io/component: database
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-bookworm  # pin by digest in production
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop: ["ALL"]
          env:
            - name: POSTGRES_DB
              valueFrom:
                configMapKeyRef:
                  name: auth-config
                  key: POSTGRES_DB
            - name: POSTGRES_USER
              valueFrom:
                configMapKeyRef:
                  name: auth-config
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_INITDB_ARGS
              value: "--auth-host=scram-sha-256 --auth-local=scram-sha-256"
          ports:
            - name: postgres
              containerPort: 5432
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: tmp
              mountPath: /tmp
            - name: run
              mountPath: /var/run/postgresql
            - name: initdb
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
          resources:
            requests:
              cpu: "100m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "1Gi"
          livenessProbe:
            exec:
              command: ["pg_isready", "-q", "-h", "127.0.0.1", "-p", "5432"]
            initialDelaySeconds: 20
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 6
          readinessProbe:
            exec:
              command: ["pg_isready", "-q", "-h", "127.0.0.1", "-p", "5432"]
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
      volumes:
        - name: tmp
          emptyDir: {}
        - name: run
          emptyDir: {}
        - name: initdb
          configMap:
            name: postgres-initdb
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 10Gi
```
```yaml
# === FILE: k8s/redis.yaml ===
# NOTE: the official redis image runs as UID/GID 999 (user "redis").
# Verify with:  docker run --rm redis:7.4.1-alpine id redis
# The password is passed via argv (visible in `ps` inside the pod); for a
# stricter posture, mount it as a file and use `--include /etc/redis/redis.conf`.
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: auth-system
  labels:
    app.kubernetes.io/name: redis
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
    app.kubernetes.io/component: cache
spec:
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: redis
  template:
    metadata:
      labels:
        app.kubernetes.io/name: redis
        app.kubernetes.io/component: cache
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: redis
          image: redis:7.4.1-alpine  # pin by digest in production
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop: ["ALL"]
          command: ["sh", "-c"]
          args:
            - >
              exec redis-server
              --requirepass "$REDIS_PASSWORD"
              --protected-mode yes
              --save ""
              --appendonly no
              --dir /tmp
              --bind 0.0.0.0
              --port 6379
              --maxmemory 128mb
              --maxmemory-policy volatile-lru
          env:
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: REDIS_PASSWORD
          ports:
            - name: redis
              containerPort: 6379
          volumeMounts:
            - name: tmp
              mountPath: /tmp
          resources:
            requests:
              cpu: "50m"
              memory: "64Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          livenessProbe:
            exec:
              command: ["sh", "-c", "redis-cli -a \"$REDIS_PASSWORD\" --no-auth-warning ping | grep -q PONG"]
            initialDelaySeconds: 10
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 6
          readinessProbe:
            exec:
              command: ["sh", "-c", "redis-cli -a \"$REDIS_PASSWORD\" --no-auth-warning ping | grep -q PONG"]
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
      volumes:
        - name: tmp
          emptyDir: {}
```
```yaml
# === FILE: k8s/auth-service.yaml ===
apiVersion: v1
kind: ServiceAccount
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: auth-service
  ports:
    - name: http
      port: 8000
      targetPort: http
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/component: api
spec:
  replicas: 2
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth-service
        app.kubernetes.io/component: api
    spec:
      serviceAccountName: auth-service
      automountServiceAccountToken: false
      terminationGracePeriodSeconds: 30
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-service
          image: ghcr.io/your-org/auth-service:1.0.0  # pin by digest in production
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop: ["ALL"]
          envFrom:
            - configMapRef:
                name: auth-config
            - secretRef:
                name: auth-secrets
          ports:
            - name: http
              containerPort: 8000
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
            initialDelaySeconds: 5
            periodSeconds: 5
            timeoutSeconds: 3
            failureThreshold: 12
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 20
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
          emptyDir: {}
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                labelSelector:
                  matchLabels:
                    app.kubernetes.io/name: auth-service
                topologyKey: kubernetes.io/hostname
---
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: auth-service
  namespace: auth-system
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
```
```yaml
# === FILE: k8s/networkpolicy.yaml ===
# Zero-trust posture: default-deny everything, then open only what is needed.
# NetworkPolicies are additive; a pod is allowed if ANY policy permits the flow.
# Requires a CNI that enforces NetworkPolicy (Calico, Cilium, ...).
---
# 1. Deny all ingress and egress for every pod in the namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: auth-system
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# 2. Allow DNS resolution (kube-dns) for every pod in the namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: auth-system
spec:
  podSelector: {}
  policyTypes:
    - Egress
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
# 3. PostgreSQL: reachable ONLY from auth-service pods, on 5432 only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-from-auth-service
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: postgres
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: auth-service
      ports:
        - protocol: TCP
          port: 5432
---
# 4. Redis: reachable ONLY from auth-service pods, on 6379 only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-allow-from-auth-service
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: redis
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: auth-service
      ports:
        - protocol: TCP
          port: 6379
---
# 5. auth-service ingress: ONLY from the ingress controller namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-allow-ingress
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes:
    - Ingress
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
# 6. auth-service egress: ONLY to postgres and redis (DNS is allowed by #2).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-allow-egress
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes:
    - Egress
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
```
```yaml
# === FILE: k8s/ingress.yaml ===
# TLS termination is expected to be handled by cert-manager (or an equivalent
# controller). The NetworkPolicy above only admits traffic from ingress-nginx.
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: auth-service
  namespace: auth-system
  labels:
    app.kubernetes.io/name: auth-service
  annotations:
    nginx.ingress.kubernetes.io/ssl-redirect: "true"
    nginx.ingress.kubernetes.io/force-ssl-redirect: "true"
spec:
  ingressClassName: nginx
  tls:
    - hosts:
        - auth.example.com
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
                  number: 8000
```
```markdown
# === FILE: k8s/README.md ===
# Auth service — deployment runbook

## 1. Build and push the image

```bash
docker build -t ghcr.io/your-org/auth-service:1.0.0 ./auth-service
docker push ghcr.io/your-org/auth-service:1.0.0
```

## 2. Create the namespace and non-secret config

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/postgres-initdb.yaml
```

## 3. Create the Secret (never commit real values)

```bash
kubectl -n auth-system create secret generic auth-secrets \
  --from-literal=JWT_SECRET="$(openssl rand -base64 48)" \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)" \
  --from-literal=REDIS_PASSWORD="$(openssl rand -base64 32)" \
  --from-literal=REDIS_URL="redis://:$(openssl rand -base64 32)@redis.auth-system.svc.cluster.local:6379/0" \
  --dry-run=client -o yaml | kubectl apply -f -
```

`k8s/secret.template.yaml` documents the required keys; it contains no usable
credentials and must not be applied as-is.

## 4. Apply the workloads and policies

```bash
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/redis.yaml
kubectl apply -f k8s/auth-service.yaml
kubectl apply -f k8s/networkpolicy.yaml
kubectl apply -f k8s/ingress.yaml   # optional
```

## 5. Verify

```bash
kubectl -n auth-system get pods,svc,networkpolicy
kubectl -n auth-system logs deploy/auth-service

# Smoke test through a port-forward (bypasses the ingress NetworkPolicy)
kubectl -n auth-system port-forward svc/auth-service 8000:8000 &
curl -s localhost:8000/healthz
curl -s -X POST localhost:8000/register \
  -H 'Content-Type: application/json' \
  -d '{"email":"user@example.com","password":"correct-horse-battery-staple"}'
TOKEN=$(curl -s -X POST localhost:8000/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"user@example.com","password":"correct-horse-battery-staple"}' | jq -r .access_token)
curl -s localhost:8000/me -H "Authorization: Bearer $TOKEN"
```

## Operational notes

- **Kubelet probes.** Probes originate from the node. Most CNIs (Calico, Cilium
  defaults) permit host→pod traffic; if yours does not, add an ingress rule for
  the node CIDR on port 8000.
- **Postgres/Redis UIDs.** Both images run as UID/GID 999. Confirm with
  `docker run --rm <image> id <user>` before pinning `runAsUser`.
- **Storage.** The StatefulSet uses `volumeClaimTemplates`; a default
  StorageClass is required. Add backups — `emptyDir` is not used for PGDATA.
- **Supply chain.** Pin images by digest and generate a hash-pinned
  `requirements.lock` (`pip-compile --generate-hashes`). Run `pip-audit` and a
  container image scanner in CI.
- **Rate limiting.** `X-Forwarded-For` is trusted only from 127.0.0.1. If you
  terminate TLS at ingress-nginx and want per-client limits, set
  `--forwarded-allow-ips` to the ingress pod CIDR.
- **Account enumeration.** `/login` always returns the same 401 and performs a
  dummy bcrypt verification. `/register` returns 409 for duplicates, which does
  reveal existence; switch to a 202-always flow if that matters to you.
- **Token revocation.** Sessions live in Redis with a TTL equal to the access
  token lifetime. `sessions.revoke_all_sessions()` is available for a future
  "log out everywhere" endpoint.
```