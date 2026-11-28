"""FastAPI authentication microservice.

Endpoints
---------
POST /register   create a user, return an access/refresh token pair
POST /login      exchange credentials for a token pair
POST /refresh    rotate a refresh token for a new pair
POST /logout     revoke the current access-token session
GET  /me         return the authenticated user
GET  /healthz    liveness probe
GET  /readyz     readiness probe (PostgreSQL + Redis)
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .config import get_settings
from .database import Base, engine, get_session
from .models import User
from .redis_client import (
    cache_session,
    close_redis,
    drop_session,
    get_cached_session,
    get_redis,
    track_session,
)
from .schemas import (
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from .security import (
    burn_password_check,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)

logger = logging.getLogger(__name__)
settings = get_settings()

bearer_scheme = HTTPBearer(auto_error=False, description="Bearer access token")
DbSession = Annotated[AsyncSession, Depends(get_session)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Dev convenience: create tables on boot. Use Alembic migrations in production.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    logger.info("auth service started (env=%s)", settings.environment)
    yield
    await engine.dispose()
    await close_redis()


app = FastAPI(
    title="Auth Service",
    version="1.0.0",
    description="Registration, login and session-cached identity endpoints.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _issue_tokens(user: User) -> TokenResponse:
    """Mint a token pair and mirror both token ids into Redis."""
    access_jti = str(uuid.uuid4())
    refresh_jti = str(uuid.uuid4())
    user_id = str(user.id)

    await cache_session(
        access_jti, {"sub": user_id, "type": "access"}, settings.access_token_ttl_seconds
    )
    await cache_session(
        refresh_jti,
        {"sub": user_id, "type": "refresh"},
        settings.refresh_token_ttl_seconds,
    )
    await track_session(user_id, access_jti)
    await track_session(user_id, refresh_jti)

    return TokenResponse(
        access_token=create_access_token(user_id, access_jti),
        refresh_token=create_refresh_token(user_id, refresh_jti),
        expires_in=settings.access_token_ttl_seconds,
        user=UserResponse.model_validate(user),
    )


async def get_current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    db: DbSession,
) -> User:
    """Resolve the caller from a bearer access token backed by a live Redis session."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("Not authenticated")

    try:
        claims = decode_token(credentials.credentials)
    except jwt.PyJWTError:
        raise _unauthorized("Invalid or expired token")

    if claims.get("type") != "access":
        raise _unauthorized("Wrong token type")

    jti = claims.get("jti")
    subject = claims.get("sub")
    if not jti or not subject:
        raise _unauthorized("Malformed token")

    cached = await get_cached_session(jti)
    if cached is None or cached.get("sub") != subject:
        raise _unauthorized("Session has been revoked")

    try:
        user_id = uuid.UUID(subject)
    except ValueError:
        raise _unauthorized("Malformed token subject")

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized("User not found or disabled")

    request.state.jti = jti
    request.state.user_id = str(user.id)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


@app.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
)
async def register(payload: RegisterRequest, db: DbSession) -> TokenResponse:
    email = payload.email
    existing = await db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )

    user = User(email=email, hashed_password=hash_password(payload.password))
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:  # lost a race against a concurrent registration
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="Email already registered"
        )
    await db.refresh(user)

    logger.info("registered user %s", user.id)
    return await _issue_tokens(user)


@app.post("/login", response_model=TokenResponse, summary="Authenticate a user")
async def login(payload: LoginRequest, db: DbSession) -> TokenResponse:
    user = await db.scalar(select(User).where(User.email == payload.email))

    if user is None:
        burn_password_check(payload.password)
        raise _unauthorized("Invalid email or password")

    if not verify_password(payload.password, user.hashed_password):
        raise _unauthorized("Invalid email or password")

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled"
        )

    logger.info("login succeeded for user %s", user.id)
    return await _issue_tokens(user)


@app.post("/refresh", response_model=TokenResponse, summary="Rotate a refresh token")
async def refresh(payload: RefreshRequest, db: DbSession) -> TokenResponse:
    try:
        claims = decode_token(payload.refresh_token)
    except jwt.PyJWTError:
        raise _unauthorized("Invalid or expired refresh token")

    if claims.get("type") != "refresh":
        raise _unauthorized("Wrong token type")

    jti = claims.get("jti")
    subject = claims.get("sub")
    if not jti or not subject:
        raise _unauthorized("Malformed token")

    cached = await get_cached_session(jti)
    if cached is None or cached.get("type") != "refresh":
        raise _unauthorized("Refresh session has been revoked")

    try:
        user_id = uuid.UUID(subject)
    except ValueError:
        raise _unauthorized("Malformed token subject")

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _unauthorized("User not found or disabled")

    # Rotate: the presented refresh token is single-use.
    await drop_session(jti, str(user.id))
    return await _issue_tokens(user)


@app.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current access token",
)
async def logout(request: Request, user: CurrentUser) -> None:
    await drop_session(request.state.jti, str(user.id))


@app.get("/me", response_model=UserResponse, summary="Return the authenticated user")
async def me(user: CurrentUser) -> UserResponse:
    return UserResponse.model_validate(user)


@app.get("/healthz", summary="Liveness probe")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", summary="Readiness probe")
async def readyz(db: DbSession) -> dict[str, str]:
    await db.execute(text("SELECT 1"))
    await get_redis().ping()
    return {"status": "ready"}
