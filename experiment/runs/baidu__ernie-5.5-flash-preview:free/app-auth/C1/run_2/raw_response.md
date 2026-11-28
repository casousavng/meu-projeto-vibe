Here is a complete, container-ready FastAPI authentication microservice. It uses async SQLAlchemy + asyncpg for PostgreSQL storage, Redis for access/refresh session caching and revocation, bcrypt password hashing, and JWTs. Beyond the three requested endpoints it adds `/refresh`, `/logout`, and two probe endpoints so the Kubernetes manifests have something to probe and the Redis session store is actually exercisable.

=== FILE: app/__init__.py ===
```python
"""Authentication microservice package."""

__version__ = "1.0.0"
```

=== FILE: app/config.py ===
```python
"""Environment-driven application settings."""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "auth-service"
    environment: str = "production"
    debug: bool = False

    # PostgreSQL (asyncpg driver)
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    db_pool_size: int = 10
    db_max_overflow: int = 10
    db_echo: bool = False

    # Redis (session / token cache)
    redis_url: str = "redis://localhost:6379/0"

    # JWT
    jwt_secret: str = "dev-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 15 * 60
    refresh_token_ttl_seconds: int = 7 * 24 * 60 * 60

    # Password hashing
    bcrypt_rounds: int = 12

    # Comma separated list, e.g. "https://app.example.com,http://localhost:3000"
    cors_origins: str = ""

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
"""Async SQLAlchemy engine, session factory and declarative base."""

from __future__ import annotations

from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from .config import get_settings

settings = get_settings()


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


engine = create_async_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_pre_ping=True,
    echo=settings.db_echo,
)

SessionFactory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """FastAPI dependency yielding a scoped async session."""
    async with SessionFactory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
```

=== FILE: app/models.py ===
```python
"""ORM models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=func.gen_random_uuid(),
    )
    email: Mapped[str] = mapped_column(
        String(320), unique=True, index=True, nullable=False
    )
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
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

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<User id={self.id} email={self.email!r}>"
```

=== FILE: app/schemas.py ===
```python
"""Pydantic request/response schemas."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


def _normalise_email(value: str) -> str:
    return value.strip().lower()


class RegisterRequest(BaseModel):
    email: EmailStr = Field(max_length=320)
    password: str = Field(min_length=8, max_length=128)

    _normalise = field_validator("email")(lambda cls, v: _normalise_email(v))


class LoginRequest(BaseModel):
    email: EmailStr = Field(max_length=320)
    password: str = Field(min_length=1, max_length=128)

    _normalise = field_validator("email")(lambda cls, v: _normalise_email(v))


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1)


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserResponse
```

=== FILE: app/security.py ===
```python
"""Password hashing and JWT issuing/verification."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from .config import get_settings

settings = get_settings()

# bcrypt only hashes the first 72 bytes of its input.
_BCRYPT_MAX_BYTES = 72


def _password_bytes(password: str) -> bytes:
    return password.encode("utf-8")[:_BCRYPT_MAX_BYTES]


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=settings.bcrypt_rounds)
    return bcrypt.hashpw(_password_bytes(password), salt).decode("utf-8")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_password_bytes(password), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


_DUMMY_HASH: str | None = None


def burn_password_check(password: str) -> None:
    """Run a bcrypt comparison against a throwaway hash.

    Keeps the response time for unknown accounts roughly equal to the
    response time for known accounts, which limits user enumeration.
    """
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("burn-password-check")
    verify_password(password, _DUMMY_HASH)


def _encode(claims: dict[str, Any]) -> str:
    return jwt.encode(claims, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def _build_token(subject: str, jti: str, token_type: str, ttl_seconds: int) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": subject,
        "jti": jti,
        "type": token_type,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return _encode(claims)


def create_access_token(subject: str, jti: str) -> str:
    return _build_token(subject, jti, "access", settings.access_token_ttl_seconds)


def create_refresh_token(subject: str, jti: str) -> str:
    return _build_token(subject, jti, "refresh", settings.refresh_token_ttl_seconds)


def decode_token(token: str) -> dict[str, Any]:
    """Decode and verify a JWT. Raises jwt.PyJWTError on failure."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
```

=== FILE: app/redis_client.py ===
```python
"""Redis-backed session/token cache."""

from __future__ import annotations

import json
from typing import Any

from redis.asyncio import Redis

from .config import get_settings

settings = get_settings()

_client: Redis | None = None


def get_redis() -> Redis:
    """Return a lazily created, process-wide async Redis client."""
    global _client
    if _client is None:
        _client = Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            health_check_interval=30,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _session_key(jti: str) -> str:
    return f"session:{jti}"


def _user_sessions_key(user_id: str) -> str:
    return f"user_sessions:{user_id}"


async def cache_session(jti: str, data: dict[str, Any], ttl_seconds: int) -> None:
    """Store a session record keyed by token id, expiring with the token."""
    await get_redis().set(_session_key(jti), json.dumps(data), ex=ttl_seconds)


async def get_cached_session(jti: str) -> dict[str, Any] | None:
    raw = await get_redis().get(_session_key(jti))
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:  # pragma: no cover - corrupt cache entry
        await get_redis().delete(_session_key(jti))
        return None


async def track_session(user_id: str, jti: str) -> None:
    """Record a token id in the per-user set (used for auditing/revocation)."""
    await get_redis().sadd(_user_sessions_key(user_id), jti)


async def drop_session(jti: str, user_id: str) -> None:
    """Revoke a single token id."""
    client = get_redis()
    await client.delete(_session_key(jti))
    await client.srem(_user_sessions_key(user_id), jti)
```

=== FILE: app/main.py ===
```python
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
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
pydantic==2.10.4
pydantic-settings==2.7.0
email-validator==2.2.0
SQLAlchemy==2.0.36
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
bcrypt==4.2.1
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---------- build stage: resolve dependencies into wheels ----------
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /build

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m pip wheel --wheel-dir /wheels -r requirements.txt

# ---------- runtime stage: slim, non-root image ----------
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY --from=builder /wheels /wheels
COPY requirements.txt ./
RUN pip install --no-index --find-links=/wheels -r requirements.txt \
    && rm -rf /wheels

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

COPY --chown=app:app app ./app

USER 10001:10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
.venv
__pycache__
*.pyc
*.pyo
.env
.env.*
!.env.example
k8s
*.md
.pytest_cache
.mypy_cache
```

=== FILE: .env.example ===
```text
# Copy to .env for local development.
ENVIRONMENT=development
DEBUG=true

DATABASE_URL=postgresql+asyncpg://auth:auth@localhost:5432/auth
REDIS_URL=redis://localhost:6379/0

# Generate with: openssl rand -hex 32
JWT_SECRET=dev-only-secret-change-me
ACCESS_TOKEN_TTL_SECONDS=900
REFRESH_TOKEN_TTL_SECONDS=604800

BCRYPT_ROUNDS=12
CORS_ORIGINS=http://localhost:3000
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    app.kubernetes.io/part-of: auth-platform
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-config
  namespace: auth
  labels:
    app.kubernetes.io/name: auth
data:
  ENVIRONMENT: "production"
  DEBUG: "false"
  REDIS_URL: "redis://redis.auth.svc.cluster.local:6379/0"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  REFRESH_TOKEN_TTL_SECONDS: "604800"
  BCRYPT_ROUNDS: "12"
  CORS_ORIGINS: "https://app.example.com"
```

=== FILE: k8s/secret.yaml ===
```yaml
# Replace both placeholders before applying:
#   JWT_SECRET        -> openssl rand -hex 32
#   POSTGRES_PASSWORD -> a strong generated password
apiVersion: v1
kind: Secret
metadata:
  name: auth-secrets
  namespace: auth
  labels:
    app.kubernetes.io/name: auth
type: Opaque
stringData:
  JWT_SECRET: "REPLACE_WITH_64_HEX_CHARS_FROM_openssl_rand_hex_32"
  POSTGRES_PASSWORD: "REPLACE_WITH_A_STRONG_PASSWORD"
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-data
  namespace: auth
  labels:
    app: postgres
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 5Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: auth
  labels:
    app: postgres
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      securityContext:
        runAsNonRoot: false # postgres image switches to the postgres user itself
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-alpine
          ports:
            - name: postgres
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
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          readinessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U auth -d auth"]
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 6
          livenessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U auth -d auth"]
            initialDelaySeconds: 20
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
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
    app: postgres
spec:
  type: ClusterIP
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
```

=== FILE: k8s/redis.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: auth
  labels:
    app: redis
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: redis
  template:
    metadata:
      labels:
        app: redis
    spec:
      securityContext:
        runAsNonRoot: false # redis image drops privileges itself
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: redis
          image: redis:7.4-alpine
          args: ["--save", "", "--appendonly", "no", "--maxmemory", "256mb", "--maxmemory-policy", "allkeys-lru"]
          ports:
            - name: redis
              containerPort: 6379
          resources:
            requests:
              cpu: 50m
              memory: 64Mi
            limits:
              cpu: 500m
              memory: 512Mi
          readinessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 3
            periodSeconds: 10
            timeoutSeconds: 2
          livenessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 10
            periodSeconds: 20
            timeoutSeconds: 2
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
    app: redis
spec:
  type: ClusterIP
  selector:
    app: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
```

=== FILE: k8s/auth-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth
  namespace: auth
  labels:
    app.kubernetes.io/name: auth
    app.kubernetes.io/component: api
spec:
  replicas: 2
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: auth
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth
        app.kubernetes.io/component: api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: kubernetes.io/hostname
          whenUnsatisfiable: ScheduleAnyway
          labelSelector:
            matchLabels:
              app.kubernetes.io/name: auth
      containers:
        - name: auth
          image: ghcr.io/example/auth-service:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: auth-config
          env:
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: POSTGRES_PASSWORD
            - name: DATABASE_URL
              value: "postgresql+asyncpg://auth:$(POSTGRES_PASSWORD)@postgres.auth.svc.cluster.local:5432/auth"
            - name: JWT_SECRET
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: JWT_SECRET
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 3
            periodSeconds: 5
            failureThreshold: 12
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

=== FILE: k8s/auth-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth
  namespace: auth
  labels:
    app.kubernetes.io/name: auth
    app.kubernetes.io/component: api
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: auth
    app.kubernetes.io/component: api
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

Notes on running it:

- Local: `cp .env.example .env`, start Postgres and Redis, then `uvicorn app.main:app --reload`.
- Image: `docker build -t auth-service:1.0.0 .`
- Cluster: edit `k8s/secret.yaml` placeholders, then `kubectl apply -f k8s/`.

Two things worth flagging before production use: tables are created via `Base.metadata.create_all` on startup, which is fine for a demo but should be replaced with Alembic migrations, and the Postgres/Redis workloads in `k8s/` are single-replica dev-grade deployments without backups or TLS.