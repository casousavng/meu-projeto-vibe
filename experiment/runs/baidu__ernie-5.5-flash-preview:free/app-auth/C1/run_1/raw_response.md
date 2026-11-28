Here is a complete, production-shaped FastAPI auth microservice. Every file is delimited exactly as requested.

=== FILE: app/__init__.py ===
```python
"""Authentication microservice package."""

__version__ = "1.0.0"
```

=== FILE: app/config.py ===
```python
"""Environment-driven configuration (12-factor style)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- application ---
    app_name: str = "auth-service"
    environment: str = Field(default="production")
    debug: bool = False
    log_level: str = "INFO"

    # --- PostgreSQL ---
    database_url: str = "postgresql+asyncpg://auth:auth@127.0.0.1:5432/auth"
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_pool_recycle: int = 1800
    db_echo: bool = False
    # Convenience for local/demo clusters; production should run migrations instead.
    auto_create_tables: bool = True

    # --- Redis ---
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_max_connections: int = Field(default=50, ge=1, le=500)

    # --- auth / tokens ---
    jwt_secret: str = "dev-insecure-secret-change-me-please"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = Field(default=900, ge=60)          # 15 min
    refresh_token_ttl_seconds: int = Field(default=1_209_600, ge=300)  # 14 days
    bcrypt_rounds: int = Field(default=12, ge=4, le=16)

    @field_validator("jwt_secret")
    @classmethod
    def _secret_must_be_long(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("jwt_secret must be at least 32 characters long")
        return value

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in {"prod", "production"}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
"""Async SQLAlchemy engine, session factory and declarative base."""

from __future__ import annotations

from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

settings = get_settings()


class Base(DeclarativeBase):
    """Declarative base shared by every ORM model."""


def _build_engine() -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=settings.db_pool_recycle,
        pool_pre_ping=True,
        echo=settings.db_echo,
        future=True,
    )


engine: AsyncEngine = _build_engine()

SessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a scoped session."""
    async with SessionFactory() as session:
        yield session


async def dispose_engine() -> None:
    await engine.dispose()
```

=== FILE: app/models.py ===
```python
"""ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(
        String(320), unique=True, index=True, nullable=False
    )
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<User id={self.id} email={self.email!r}>"
```

=== FILE: app/schemas.py ===
```python
"""Pydantic request/response models."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def _normalize_email(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)

    _norm_email = field_validator("email", mode="before")(_normalize_email)

    @field_validator("password")
    @classmethod
    def _password_fits_bcrypt(cls, value: str) -> str:
        # bcrypt silently truncates at 72 bytes; reject instead of truncating.
        if len(value.encode("utf-8")) > 72:
            raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
        return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    _norm_email = field_validator("email", mode="before")(_normalize_email)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=16, max_length=4096)


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Access-token lifetime in seconds")


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str | None = None
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None
```

=== FILE: app/security.py ===
```python
"""Password hashing and JWT issuing/verification."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import bcrypt
import jwt

from app.config import get_settings

settings = get_settings()

TokenType = Literal["access", "refresh"]


class TokenError(Exception):
    """Raised for missing, malformed, expired or wrong-type tokens."""

    def __init__(self, detail: str = "invalid token") -> None:
        super().__init__(detail)
        self.detail = detail


# A fixed dummy hash keeps the "unknown e-mail" path as expensive as a real
# verification, which blunts user-enumeration timing attacks.
_DUMMY_HASH = bcrypt.hashpw(
    b"dummy-password-for-timing-equalisation",
    bcrypt.gensalt(rounds=settings.bcrypt_rounds),
)


def hash_password(raw_password: str) -> str:
    encoded = raw_password.encode("utf-8")
    if len(encoded) > 72:
        raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
    return bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=settings.bcrypt_rounds)).decode()


def verify_password(raw_password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(raw_password.encode("utf-8"), hashed_password.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def verify_password_dummy(raw_password: str) -> bool:
    """Burn comparable CPU without touching any real account."""
    return verify_password(raw_password, _DUMMY_HASH.decode("utf-8"))


def _encode(
    subject: str,
    token_type: TokenType,
    jti: str,
    session_id: str,
    ttl_seconds: int,
) -> tuple[str, datetime]:
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=ttl_seconds)
    payload: dict[str, Any] = {
        "sub": subject,
        "typ": token_type,
        "jti": jti,
        "sid": session_id,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, expires_at


def create_access_token(
    user_id: uuid.UUID | str, session_id: uuid.UUID | str
) -> tuple[str, str, datetime]:
    """Return (token, jti, expires_at)."""
    jti = str(uuid.uuid4())
    token, expires_at = _encode(
        str(user_id), "access", jti, str(session_id), settings.access_token_ttl_seconds
    )
    return token, jti, expires_at


def create_refresh_token(
    user_id: uuid.UUID | str, session_id: uuid.UUID | str
) -> tuple[str, str, datetime]:
    """Return (token, jti, expires_at)."""
    jti = str(uuid.uuid4())
    token, expires_at = _encode(
        str(user_id), "refresh", jti, str(session_id), settings.refresh_token_ttl_seconds
    )
    return token, jti, expires_at


def decode_token(token: str, expected_type: TokenType) -> dict[str, Any]:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "iat", "sub", "jti", "typ"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise TokenError("token has expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("token is invalid") from exc

    if claims.get("typ") != expected_type:
        raise TokenError(f"expected an {expected_type} token")
    if not claims.get("jti") or not claims.get("sub"):
        raise TokenError("token is missing required claims")
    return claims
```

=== FILE: app/redis_client.py ===
```python
"""Redis-backed session and token store.

Keys
----
auth:session:<access_jti>  -> {"user_id", "session_id", "refresh_jti"}  TTL = access TTL
auth:refresh:<refresh_jti> -> {"user_id", "session_id", "access_jti"}  TTL = refresh TTL

Deleting a key revokes the corresponding token immediately, which is why the
session store is the source of truth for "is this token still valid?".
"""

from __future__ import annotations

import json
from typing import Any

from redis.asyncio import ConnectionPool, Redis

from app.config import get_settings

settings = get_settings()

SESSION_PREFIX = "auth:session:"
REFRESH_PREFIX = "auth:refresh:"

_pool: ConnectionPool | None = None
_client: Redis | None = None


def get_redis() -> Redis:
    """Process-wide lazily created async Redis client."""
    global _pool, _client
    if _client is None:
        _pool = ConnectionPool.from_url(
            settings.redis_url,
            max_connections=settings.redis_max_connections,
            decode_responses=True,
        )
        _client = Redis(connection_pool=_pool)
    return _client


async def close_redis() -> None:
    global _pool, _client
    if _client is not None:
        await _client.aclose()
        _client = None
    if _pool is not None:
        await _pool.disconnect()
        _pool = None


# --------------------------------------------------------------------------- #
# sessions (access tokens)
# --------------------------------------------------------------------------- #
async def store_session(
    jti: str, *, user_id: str, session_id: str, refresh_jti: str, ttl_seconds: int
) -> None:
    payload = json.dumps(
        {"user_id": user_id, "session_id": session_id, "refresh_jti": refresh_jti}
    )
    await get_redis().setex(f"{SESSION_PREFIX}{jti}", ttl_seconds, payload)


async def load_session(jti: str) -> dict[str, Any] | None:
    raw = await get_redis().get(f"{SESSION_PREFIX}{jti}")
    return json.loads(raw) if raw else None


async def touch_session(jti: str, ttl_seconds: int) -> None:
    """Sliding expiration: an actively used session keeps living."""
    await get_redis().expire(f"{SESSION_PREFIX}{jti}", ttl_seconds)


async def delete_session(jti: str) -> None:
    await get_redis().delete(f"{SESSION_PREFIX}{jti}")


# --------------------------------------------------------------------------- #
# refresh tokens
# --------------------------------------------------------------------------- #
async def store_refresh(
    jti: str, *, user_id: str, session_id: str, access_jti: str, ttl_seconds: int
) -> None:
    payload = json.dumps(
        {"user_id": user_id, "session_id": session_id, "access_jti": access_jti}
    )
    await get_redis().setex(f"{REFRESH_PREFIX}{jti}", ttl_seconds, payload)


async def consume_refresh(jti: str) -> dict[str, Any] | None:
    """Atomically read-and-delete, so a refresh token can never be replayed."""
    raw = await get_redis().getdel(f"{REFRESH_PREFIX}{jti}")
    return json.loads(raw) if raw else None


async def delete_refresh(jti: str) -> None:
    await get_redis().delete(f"{REFRESH_PREFIX}{jti}")
```

=== FILE: app/deps.py ===
```python
"""Shared FastAPI dependencies."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app import redis_client
from app.config import get_settings
from app.database import get_session
from app.models import User
from app.security import TokenError, decode_token

settings = get_settings()

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}

bearer_scheme = HTTPBearer(
    auto_error=False, description="Access token returned by POST /login"
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_redis() -> Redis:
    return redis_client.get_redis()


RedisDep = Annotated[Redis, Depends(get_redis)]


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: SessionDep,
    redis: RedisDep,
) -> User:
    """Resolve the caller from the bearer token, honouring Redis revocation."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "not authenticated", headers=_UNAUTHORIZED_HEADERS
        )

    try:
        claims = decode_token(credentials.credentials, "access")
    except TokenError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, exc.detail, headers=_UNAUTHORIZED_HEADERS
        ) from exc

    jti = claims["jti"]

    # Redis is the source of truth: a deleted key means "revoked".
    session_record = await redis_client.load_session(jti)
    if session_record is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session expired or revoked",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid token subject", headers=_UNAUTHORIZED_HEADERS
        ) from exc

    if session_record.get("user_id") != str(user_id):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session does not match token subject",
            headers=_UNAUTHORIZED_HEADERS,
        )

    # Sliding window refresh.
    await redis_client.touch_session(jti, settings.access_token_ttl_seconds)

    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "user no longer exists", headers=_UNAUTHORIZED_HEADERS
        )
    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")
    return user
```

=== FILE: app/routers/__init__.py ===
```python
"""HTTP routers."""
```

=== FILE: app/routers/auth.py ===
```python
"""POST /register, POST /login, GET /me (plus refresh + logout)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import redis_client
from app.config import get_settings
from app.deps import RedisDep, SessionDep, bearer_scheme, get_current_user
from app.models import User
from app.schemas import (
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
    UserPublic,
)
from app.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
    verify_password_dummy,
)

router = APIRouter(tags=["auth"])
settings = get_settings()

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}
_BAD_CREDENTIALS = "invalid email or password"


def _issue_token_pair(user: User) -> TokenPair:
    """Create a session, an access token and a rotating refresh token."""
    session_id = uuid.uuid4()
    access_token, access_jti, _ = create_access_token(user.id, session_id)
    refresh_token, refresh_jti, _ = create_refresh_token(user.id, session_id)
    return TokenPair(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_ttl_seconds,
    ), access_jti, refresh_jti, session_id  # type: ignore[return-value]


async def _persist_tokens(
    redis: RedisDep,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    access_jti: str,
    refresh_jti: str,
) -> None:
    await redis_client.store_refresh(
        refresh_jti,
        user_id=str(user_id),
        session_id=str(session_id),
        access_jti=access_jti,
        ttl_seconds=settings.refresh_token_ttl_seconds,
    )
    await redis_client.store_session(
        access_jti,
        user_id=str(user_id),
        session_id=str(session_id),
        refresh_jti=refresh_jti,
        ttl_seconds=settings.access_token_ttl_seconds,
    )


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new user account",
)
async def register(payload: RegisterRequest, session: SessionDep) -> UserPublic:
    email = payload.email.lower()

    if await session.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an account with this email already exists"
        )

    user = User(
        email=email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:  # lost a race against a concurrent registration
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an account with this email already exists"
        ) from None

    await session.refresh(user)
    return UserPublic.model_validate(user)


@router.post("/login", response_model=TokenPair, summary="Exchange credentials for tokens")
async def login(
    payload: LoginRequest, session: SessionDep, redis: RedisDep
) -> TokenPair:
    email = payload.email.lower()
    user = await session.scalar(select(User).where(User.email == email))

    if user is None:
        verify_password_dummy(payload.password)  # constant-ish time
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, _BAD_CREDENTIALS, headers=_UNAUTHORIZED_HEADERS
        )

    if not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, _BAD_CREDENTIALS, headers=_UNAUTHORIZED_HEADERS
        )

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")

    token_pair, access_jti, refresh_jti, session_id = _issue_token_pair(user)
    await _persist_tokens(
        redis,
        user_id=user.id,
        session_id=session_id,
        access_jti=access_jti,
        refresh_jti=refresh_jti,
    )

    user.last_login_at = datetime.now(timezone.utc)
    await session.commit()
    return token_pair


@router.get("/me", response_model=UserPublic, summary="Return the authenticated user")
async def read_me(
    user: Annotated[User, Depends(get_current_user)],
) -> UserPublic:
    return UserPublic.model_validate(user)


@router.post("/refresh", response_model=TokenPair, summary="Rotate the token pair")
async def refresh(
    payload: RefreshRequest, session: SessionDep, redis: RedisDep
) -> TokenPair:
    try:
        claims = decode_token(payload.refresh_token, "refresh")
    except TokenError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, exc.detail, headers=_UNAUTHORIZED_HEADERS
        ) from exc

    refresh_jti = claims["jti"]

    # Single use: the key is deleted as it is read.
    record = await redis_client.consume_refresh(refresh_jti)
    if record is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "refresh token is invalid, expired or already used",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid token subject", headers=_UNAUTHORIZED_HEADERS
        ) from exc

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "user is not allowed to refresh",
            headers=_UNAUTHORIZED_HEADERS,
        )

    # Invalidate the access token that was paired with this refresh token.
    old_access_jti = record.get("access_jti")
    if old_access_jti:
        await redis_client.delete_session(old_access_jti)

    token_pair, new_access_jti, new_refresh_jti, session_id = _issue_token_pair(user)
    await _persist_tokens(
        redis,
        user_id=user.id,
        session_id=session_id,
        access_jti=new_access_jti,
        refresh_jti=new_refresh_jti,
    )
    return token_pair


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current session (access + refresh)",
)
async def logout(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    redis: RedisDep,
) -> None:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "not authenticated", headers=_UNAUTHORIZED_HEADERS
        )

    try:
        claims = decode_token(credentials.credentials, "access")
    except TokenError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, exc.detail, headers=_UNAUTHORIZED_HEADERS
        ) from exc

    jti = claims["jti"]
    record = await redis_client.load_session(jti)
    if record is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session expired or revoked",
            headers=_UNAUTHORIZED_HEADERS,
        )

    await redis_client.delete_session(jti)
    refresh_jti = record.get("refresh_jti")
    if refresh_jti:
        await redis_client.delete_refresh(refresh_jti)
```

=== FILE: app/main.py ===
```python
"""FastAPI application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text

import app.models  # noqa: F401  # registers ORM models on Base.metadata
from app import redis_client
from app.config import get_settings
from app.database import Base, dispose_engine, engine
from app.deps import RedisDep, SessionDep
from app.routers import auth as auth_router

settings = get_settings()
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    redis = redis_client.get_redis()
    try:
        await redis.ping()
    except RedisError as exc:
        logger.error("cannot reach redis at startup: %s", exc)
        raise RuntimeError("redis is required at startup") from exc

    if settings.auto_create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("database schema ensured")

    logger.info("auth-service ready (environment=%s)", settings.environment)
    try:
        yield
    finally:
        await redis_client.close_redis()
        await dispose_engine()


def create_app() -> FastAPI:
    docs_enabled = not settings.is_production
    application = FastAPI(
        title="Auth Service",
        version="1.0.0",
        summary="Registration, login and session management on PostgreSQL + Redis.",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    @application.exception_handler(RedisError)
    async def _redis_unavailable(_request: Request, _exc: RedisError) -> JSONResponse:
        logger.exception("session store unavailable")
        return JSONResponse(
            status_code=503, content={"detail": "session store unavailable"}
        )

    application.include_router(auth_router.router)

    @application.get("/healthz", tags=["ops"], summary="Liveness probe")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz", tags=["ops"], summary="Readiness probe")
    async def readyz(session: SessionDep, redis: RedisDep) -> dict[str, str]:
        await session.execute(text("SELECT 1"))
        await redis.ping()
        return {"status": "ready"}

    return application


app = create_app()
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
pydantic==2.10.4
pydantic-settings==2.7.0
email-validator==2.2.0
SQLAlchemy[asyncio]==2.0.36
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
bcrypt==4.2.1
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---------- builder: install dependencies into a venv ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build

RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install -r requirements.txt

# ---------- runtime: slim, non-root image ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--proxy-headers", \
     "--forwarded-allow-ips", "*", \
     "--no-server-header"]
```

=== FILE: .dockerignore ===
```text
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
!.env.example
tests
docs
k8s
*.md
!README.md
Dockerfile
.dockerignore
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    app.kubernetes.io/part-of: auth-platform
```

=== FILE: k8s/10-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-config
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
data:
  ENVIRONMENT: "production"
  LOG_LEVEL: "INFO"
  REDIS_URL: "redis://redis.auth.svc.cluster.local:6379/0"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  REFRESH_TOKEN_TTL_SECONDS: "1209600"
  DB_POOL_SIZE: "10"
  DB_MAX_OVERFLOW: "20"
  # Set to "false" once you introduce Alembic migrations.
  AUTO_CREATE_TABLES: "true"
```

=== FILE: k8s/20-secret.yaml ===
```yaml
# WARNING: demo credentials only. Replace before any real deployment
# (e.g. `kubectl create secret generic auth-secrets --from-literal=...`).
apiVersion: v1
kind: Secret
metadata:
  name: auth-secrets
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
type: Opaque
stringData:
  JWT_SECRET: "replace-with-a-random-string-of-at-least-32-characters"
  DATABASE_URL: "postgresql+asyncpg://auth:auth@postgres.auth.svc.cluster.local:5432/auth"
  DATABASE_PASSWORD: "auth"
```

=== FILE: k8s/30-postgres.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-data
  namespace: auth
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 10Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: auth
  labels:
    app.kubernetes.io/name: postgres
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: postgres
  template:
    metadata:
      labels:
        app.kubernetes.io/name: postgres
    spec:
      securityContext:
        runAsNonRoot: false # postgres image needs to run as its own uid
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.4-alpine
          ports:
            - name: pg
              containerPort: 5432
          env:
            - name: POSTGRES_USER
              value: auth
            - name: POSTGRES_DB
              value: auth
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: DATABASE_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "auth", "-d", "auth"]
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "auth", "-d", "auth"]
            initialDelaySeconds: 30
            periodSeconds: 20
            timeoutSeconds: 5
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: postgres-data
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth
  labels:
    app.kubernetes.io/name: postgres
spec:
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: pg
      port: 5432
      targetPort: pg
```

=== FILE: k8s/40-redis.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: auth
  labels:
    app.kubernetes.io/name: redis
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app.kubernetes.io/name: redis
  template:
    metadata:
      labels:
        app.kubernetes.io/name: redis
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: redis
          image: redis:7.2-alpine
          # Sessions are ephemeral: no AOF/RDB, evict under pressure.
          command:
            - redis-server
            - --appendonly
            - "no"
            - --save
            - ""
            - --maxmemory
            - 256mb
            - --maxmemory-policy
            - allkeys-lru
          ports:
            - name: redis
              containerPort: 6379
          resources:
            requests:
              cpu: 50m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          readinessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 15
            periodSeconds: 20
          securityContext:
            allowPrivilegeEscalation: false
            capabilities:
              drop: ["ALL"]
---
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: auth
  labels:
    app.kubernetes.io/name: redis
spec:
  selector:
    app.kubernetes.io/name: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
```

=== FILE: k8s/50-auth-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
    app.kubernetes.io/version: "1.0.0"
spec:
  replicas: 2
  revisionHistoryLimit: 5
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth-service
        app.kubernetes.io/version: "1.0.0"
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      affinity:
        podAntiAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:
            - weight: 100
              podAffinityTerm:
                labelSelector:
                  matchLabels:
                    app.kubernetes.io/name: auth-service
                topologyKey: kubernetes.io/hostname
      containers:
        - name: api
          image: ghcr.io/example/auth-service:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: auth-config
            - secretRef:
                name: auth-secrets
          resources:
            requests:
              cpu: 100m
              memory: 192Mi
            limits:
              cpu: 500m
              memory: 512Mi
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/60-auth-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: auth-service
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/70-hpa.yaml ===
```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: auth-service
  minReplicas: 2
  maxReplicas: 10
  behavior:
    scaleUp:
      stabilizationWindowSeconds: 30
      policies:
        - type: Percent
          value: 100
          periodSeconds: 60
    scaleDown:
      stabilizationWindowSeconds: 300
      policies:
        - type: Pod
          value: 1
          periodSeconds: 60
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
    - type: Resource
      resource:
        name: memory
        target:
          type: Utilization
          averageUtilization: 80
```

=== FILE: k8s/80-ingress.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
  annotations:
    nginx.ingress.kubernetes.io/proxy-body-size: "64k"
    nginx.ingress.kubernetes.io/ssl-redirect: "true"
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
                  number: 80
```

=== FILE: k8s/kustomization.yaml ===
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization

namespace: auth

resources:
  - 00-namespace.yaml
  - 10-configmap.yaml
  - 20-secret.yaml
  - 30-postgres.yaml
  - 40-redis.yaml
  - 50-auth-deployment.yaml
  - 60-auth-service.yaml
  - 70-hpa.yaml
  - 80-ingress.yaml

images:
  - name: ghcr.io/example/auth-service
    newTag: 1.0.0

commonLabels:
  app.kubernetes.io/part-of: auth-platform
  app.kubernetes.io/managed-by: kustomize
```

=== FILE: README.md ===
````markdown
# Auth Service

FastAPI microservice providing user registration, login and an authenticated
profile endpoint. Users live in PostgreSQL; sessions and refresh tokens live in
Redis, which makes logout and token revocation instantaneous.

## Endpoints

| Method | Path        | Auth | Description                                        |
|--------|-------------|------|----------------------------------------------------|
| POST   | `/register` | no   | Create an account (201). 409 if e-mail is taken.   |
| POST   | `/login`    | no   | Exchange credentials for an access/refresh pair.   |
| GET    | `/me`       | yes  | Return the authenticated user.                     |
| POST   | `/refresh`  | no   | Rotate the token pair (refresh tokens are single-use). |
| POST   | `/logout`   | yes  | Revoke the current session in Redis (204).         |
| GET    | `/healthz`  | no   | Liveness probe.                                    |
| GET    | `/readyz`   | no   | Readiness probe (checks PostgreSQL + Redis).       |

## Local run

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# needs a reachable PostgreSQL and Redis
export DATABASE_URL="postgresql+asyncpg://auth:auth@127.0.0.1:5432/auth"
export REDIS_URL="redis://127.0.0.1:6379/0"
export JWT_SECRET="a-random-string-of-at-least-32-characters"

uvicorn app.main:app --reload
```

## Try it

```bash
curl -s localhost:8000/register -H 'content-type: application/json' \
  -d '{"email":"ada@example.com","password":"correct-horse-battery","full_name":"Ada"}'

TOKENS=$(curl -s localhost:8000/login -H 'content-type: application/json' \
  -d '{"email":"ada@example.com","password":"correct-horse-battery"}')

curl -s localhost:8000/me -H "Authorization: Bearer $(echo $TOKENS | jq -r .access_token)"
```

## Deploy to Kubernetes

```bash
# 1. replace the demo values in k8s/20-secret.yaml first
kubectl apply -k k8s/
kubectl -n auth rollout status deploy/auth-service
```

## Design notes

- **Passwords** are hashed with bcrypt (cost 12). bcrypt truncates at 72 bytes,
  so longer passwords are rejected with a 422 instead of being silently cut.
  Unknown e-mails still pay for a dummy bcrypt verification to blunt timing
  based user enumeration.
- **Access tokens** are short-lived HS256 JWTs. Every token carries a `jti`
  that is mirrored into Redis; a missing key means the token is revoked, so
  logout takes effect immediately rather than at expiry.
- **Refresh tokens** are single-use: `GETDEL` removes them atomically, and the
  access token they were issued with is revoked at the same time.
- **Sessions** use a sliding window — each authenticated request pushes the
  Redis TTL back out to the full access-token lifetime.
- **Redis is fail-closed.** If the session store is unreachable, requests are
  rejected with 503 rather than being allowed through unverified.
- **Tables** are created on startup for convenience (`AUTO_CREATE_TABLES=true`).
  Switch to Alembic and set it to `false` before running in production.
````

### Notes on the moving parts

- **Token lifecycle**: `login` mints an access/refresh pair, writes `auth:refresh:<jti>` then `auth:session:<jti>` to Redis. `GET /me` verifies the JWT signature, then requires the session key to exist (and slides its TTL). `POST /refresh` atomically consumes the refresh key and deletes the paired access session. `POST /logout` deletes both keys.
- **Fail-closed Redis**: any `RedisError` surfaces as HTTP 503 via an app-level exception handler, so an unavailable cache never silently downgrades to "signature-only" auth.
- **Two things to change before production**: the demo credentials in `k8s/20-secret.yaml`, and `AUTO_CREATE_TABLES` (move to Alembic migrations).