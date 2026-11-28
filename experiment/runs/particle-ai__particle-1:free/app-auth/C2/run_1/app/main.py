"""FastAPI authentication microservice.

Endpoints: POST /register, POST /login, GET /me
Operational: GET /healthz (liveness), GET /readyz (readiness)
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import cache, db, security
from .config import get_settings
from .schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

logger = logging.getLogger("auth_service")

bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth")

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    await db.connect()
    cache.connect()
    logger.info("auth-service started")
    try:
        yield
    finally:
        await cache.disconnect()
        await db.disconnect()
        logger.info("auth-service stopped")


app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    # Interactive docs are disabled: no schema disclosure in production.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _client_ip(request: Request) -> str:
    # Deliberately does NOT trust X-Forwarded-For: it is client-controlled unless
    # the ingress is configured to overwrite it. Configure uvicorn --proxy-headers
    # with --forwarded-allow-ips set to the ingress CIDR if you need real client IPs.
    return request.client.host if request.client else "unknown"


async def _enforce_rate_limit(request: Request, bucket: str, limit: int) -> None:
    key = f"ratelimit:{bucket}:{_client_ip(request)}"
    if not await cache.hit_rate_limit(key, limit, 60):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many requests",
            headers={"Retry-After": "60"},
        )


# --------------------------------------------------------------------------- #
# Operational probes
# --------------------------------------------------------------------------- #
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        async with db.pool().acquire() as conn:
            await conn.fetchval("SELECT 1")
        await cache.client().ping()
    except Exception:  # noqa: BLE001
        logger.warning("readiness check failed", exc_info=True)
        raise HTTPException(status_code=503, detail="not ready")
    return {"status": "ready"}


# --------------------------------------------------------------------------- #
# POST /register
# --------------------------------------------------------------------------- #
@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, request: Request) -> UserResponse:
    settings = get_settings()
    await _enforce_rate_limit(request, "register", settings.register_rate_limit_per_minute)

    password_hash = security.hash_password(payload.password)

    try:
        row = await db.pool().fetchrow(
            """
            INSERT INTO users (email, password_hash)
            VALUES ($1, $2)
            ON CONFLICT (email) DO NOTHING
            RETURNING id, email, created_at
            """,
            payload.email,
            password_hash,
        )
    except asyncpg.PostgresError:
        logger.exception("registration failed")
        raise HTTPException(status_code=500, detail="registration failed")

    if row is None:
        raise HTTPException(status_code=409, detail="email already registered")

    return UserResponse(
        id=str(row["id"]),
        email=row["email"],
        created_at=row["created_at"],
    )


# --------------------------------------------------------------------------- #
# POST /login
# --------------------------------------------------------------------------- #
@app.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, request: Request) -> TokenResponse:
    settings = get_settings()
    await _enforce_rate_limit(request, "login", settings.login_rate_limit_per_minute)

    try:
        row = await db.pool().fetchrow(
            """
            SELECT id, email, password_hash, is_active
            FROM users
            WHERE email = $1
            """,
            payload.email,
        )
    except asyncpg.PostgresError:
        logger.exception("login lookup failed")
        raise HTTPException(status_code=500, detail="login failed")

    if row is None:
        # Constant-work path: no timing oracle for account existence.
        security.dummy_verify(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
            headers=_UNAUTHORIZED_HEADERS,
        )

    if not security.verify_password(row["password_hash"], payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
            headers=_UNAUTHORIZED_HEADERS,
        )

    if not row["is_active"]:
        raise HTTPException(status_code=403, detail="account disabled")

    # Opportunistic upgrade of legacy hashes.
    if security.needs_rehash(row["password_hash"]):
        try:
            new_hash = security.hash_password(payload.password)
            await db.pool().execute(
                "UPDATE users SET password_hash = $1, updated_at = now() WHERE id = $2",
                new_hash,
                row["id"],
            )
        except asyncpg.PostgresError:
            logger.warning("password rehash failed", exc_info=True)

    token, jti, ttl = security.create_access_token(str(row["id"]), row["email"])
    await cache.store_session(jti, str(row["id"]), ttl)

    return TokenResponse(access_token=token, token_type="bearer", expires_in=ttl)


# --------------------------------------------------------------------------- #
# GET /me
# --------------------------------------------------------------------------- #
@app.get("/me", response_model=UserResponse)
async def me(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing bearer token",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        claims = security.decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or expired token",
            headers=_UNAUTHORIZED_HEADERS,
        )

    jti = claims["jti"]
    if not await cache.session_exists(jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session revoked",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid token subject",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        row = await db.pool().fetchrow(
            """
            SELECT id, email, created_at
            FROM users
            WHERE id = $1 AND is_active = TRUE
            """,
            user_id,
        )
    except asyncpg.PostgresError:
        logger.exception("profile lookup failed")
        raise HTTPException(status_code=500, detail="profile lookup failed")

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="user no longer active",
            headers=_UNAUTHORIZED_HEADERS,
        )

    return UserResponse(
        id=str(row["id"]),
        email=row["email"],
        created_at=row["created_at"],
    )
