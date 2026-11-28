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
