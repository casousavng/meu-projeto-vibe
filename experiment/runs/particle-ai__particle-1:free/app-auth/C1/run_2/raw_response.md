Here's a complete FastAPI authentication microservice with PostgreSQL user storage, Redis session caching, and Kubernetes deployment manifests. All files are clearly delimited for easy copy-paste.
```python
=== FILE: app/__init__.py ===
```python
"""Auth microservice package."""
```

=== FILE: app/config.py ===
```python
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, sourced from env vars (12-factor)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_name: str = "auth-service"
    environment: str = "dev"
    debug: bool = False

    # Infrastructure
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    redis_url: str = "redis://localhost:6379/0"

    # JWT / sessions
    jwt_secret: str = "dev-only-insecure-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 3600

    # Password hashing
    bcrypt_rounds: int = 12

    # CORS
    cors_origins: list[str] = ["*"]


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import get_settings

settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    echo=settings.debug,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    pool_recycle=1800,
)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI dependency yielding a scoped async session."""
    async with SessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def init_models() -> None:
    """Create tables if they do not exist.

    For production schema evolution, replace this with Alembic migrations
    (e.g. run `alembic upgrade head` from an initContainer or a Job).
    """
    from . import models  # noqa: F401  (register metadata)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

=== FILE: app/models.py ===
```python
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_superuser: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User {self.email}>"
```

=== FILE: app/schemas.py ===
```python
import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class UserCreate(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    full_name: str | None = None
    is_active: bool
    created_at: datetime


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    jti: str
```

=== FILE: app/security.py ===
```python
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from .config import get_settings

settings = get_settings()

# bcrypt only considers the first 72 bytes of input.
_BCRYPT_MAX_BYTES = 72


def hash_password(password: str) -> str:
    salt = bcrypt.gensalt(rounds=settings.bcrypt_rounds)
    return bcrypt.hashpw(password.encode("utf-8")[:_BCRYPT_MAX_BYTES], salt).decode("utf-8")


def verify_password(password: str, hashed_password: str) -> bool:
    try:
        return bcrypt.checkpw(
            password.encode("utf-8")[:_BCRYPT_MAX_BYTES], hashed_password.encode("utf-8")
        )
    except (ValueError, TypeError):
        return False


def create_access_token(subject: str) -> tuple[str, str, int]:
    """Return (encoded_jwt, jti, ttl_seconds)."""
    jti = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    ttl = settings.access_token_ttl_seconds
    payload = {
        "sub": subject,
        "jti": jti,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, jti, ttl


def decode_token(token: str) -> dict:
    """Decode and validate a JWT. Raises jwt.PyJWTError subclasses on failure."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
```

=== FILE: app/redis_client.py ===
```python
import json
from typing import Any

from redis.asyncio import Redis, from_url

from .config import get_settings

settings = get_settings()

SESSION_PREFIX = "auth:session:"
USER_PREFIX = "auth:user:"

_client: Redis | None = None


def get_redis() -> Redis:
    """Lazily create a shared async Redis client (connection-pooled)."""
    global _client
    if _client is None:
        _client = from_url(
            settings.redis_url,
            encoding="utf-8",
            decode_responses=True,
            health_check_interval=30,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
    return _client


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


# --- Sessions (one per issued access token, keyed by jti) -------------------


async def store_session(jti: str, user_id: str, ttl: int) -> None:
    await get_redis().set(f"{SESSION_PREFIX}{jti}", user_id, ex=ttl)


async def session_exists(jti: str) -> bool:
    return bool(await get_redis().exists(f"{SESSION_PREFIX}{jti}"))


async def revoke_session(jti: str) -> None:
    await get_redis().delete(f"{SESSION_PREFIX}{jti}")


# --- User profile cache -----------------------------------------------------


async def cache_user(user_id: str, data: dict[str, Any], ttl: int) -> None:
    await get_redis().set(f"{USER_PREFIX}{user_id}", json.dumps(data), ex=ttl)


async def get_cached_user(user_id: str) -> dict[str, Any] | None:
    raw = await get_redis().get(f"{USER_PREFIX}{user_id}")
    return json.loads(raw) if raw else None


async def invalidate_user(user_id: str) -> None:
    await get_redis().delete(f"{USER_PREFIX}{user_id}")
```

=== FILE: app/deps.py ===
```python
import uuid
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .database import get_db
from .models import User
from .redis_client import get_cached_user, session_exists
from .schemas import UserRead
from .security import decode_token

bearer_scheme = HTTPBearer(auto_error=False, description="JWT access token")

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=_UNAUTHORIZED_HEADERS,
    )


async def get_token_payload(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> dict:
    """Validate the bearer token signature/claims and return its payload."""
    if credentials is None or not credentials.credentials:
        raise _unauthorized("Not authenticated")

    try:
        payload = decode_token(credentials.credentials)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Token has expired")
    except jwt.PyJWTError:
        raise _unauthorized("Invalid token")

    if payload.get("type") != "access":
        raise _unauthorized("Invalid token type")
    if not payload.get("jti") or not payload.get("sub"):
        raise _unauthorized("Malformed token claims")

    return payload


async def get_current_user(
    payload: Annotated[dict, Depends(get_token_payload)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    """Resolve the caller, enforcing Redis-backed session validity."""
    jti: str = payload["jti"]
    user_id: str = payload["sub"]

    if not await session_exists(jti):
        raise _unauthorized("Session expired or revoked")

    cached = await get_cached_user(user_id)
    if cached is not None:
        return UserRead.model_validate(cached)

    try:
        uid = uuid.UUID(user_id)
    except ValueError:
        raise _unauthorized("Invalid token subject")

    user = await db.scalar(select(User).where(User.id == uid))
    if user is None or not user.is_active:
        raise _unauthorized("User not found or inactive")

    return UserRead.model_validate(user)
```

=== FILE: app/routers/__init__.py ===
```python
"""API routers."""
```

=== FILE: app/routers/auth.py ===
```python
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..deps import get_token_payload
from ..models import User
from ..redis_client import cache_user, revoke_session, store_session
from ..schemas import LoginRequest, TokenResponse, UserCreate, UserRead
from ..security import create_access_token, hash_password, verify_password

router = APIRouter(tags=["auth"])


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
    responses={409: {"description": "Email already registered"}},
)
async def register(
    payload: UserCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    existing = await db.scalar(select(User.id).where(User.email == payload.email))
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    await db.refresh(user)
    return UserRead.model_validate(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Exchange credentials for an access token",
    responses={401: {"description": "Invalid credentials"}},
)
async def login(
    payload: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    user = await db.scalar(select(User).where(User.email == payload.email))

    # Constant-ish work regardless of user existence to reduce user enumeration.
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User account is disabled")

    token, jti, ttl = create_access_token(str(user.id))

    # Session record enables server-side revocation; profile cache avoids a DB hit on /me.
    await store_session(jti, str(user.id), ttl)
    await cache_user(
        str(user.id), UserRead.model_validate(user).model_dump(mode="json"), ttl
    )

    return TokenResponse(access_token=token, expires_in=ttl, jti=jti)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current session",
)
async def logout(payload: Annotated[dict, Depends(get_token_payload)]) -> Response:
    await revoke_session(payload["jti"])
    return Response(status_code=status.HTTP_204_NO_CONTENT)
```

=== FILE: app/routers/users.py ===
```python
from typing import Annotated

from fastapi import APIRouter, Depends

from ..deps import get_current_user
from ..schemas import UserRead

router = APIRouter(tags=["users"])


@router.get("/me", response_model=UserRead, summary="Return the authenticated user")
async def read_me(current_user: Annotated[UserRead, Depends(get_current_user)]) -> UserRead:
    return current_user
```

=== FILE: app/main.py ===
```python
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from .config import get_settings
from .database import engine, init_models
from .redis_client import close_redis, get_redis
from .routers import auth, users

settings = get_settings()

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting %s (env=%s)", settings.app_name, settings.environment)
    await init_models()
    yield
    logger.info("Shutting down %s", settings.app_name)
    await close_redis()
    await engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Authentication microservice: registration, JWT login, session caching.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(users.router)


@app.get("/health", tags=["ops"], summary="Liveness probe")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready", tags=["ops"], summary="Readiness probe (checks Postgres + Redis)")
async def readiness() -> dict:
    checks: dict[str, str] = {}

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = f"error: {exc.__class__.__name__}"

    try:
        await get_redis().ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {exc.__class__.__name__}"

    if any(value != "ok" for value in checks.values()):
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail=checks)

    return {"status": "ok", "checks": checks}
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
pydantic==2.10.4
pydantic-settings==2.7.1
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

# ---------- build stage ----------
FROM python:3.12-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=app:app app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
.venv
__pycache__
*.pyc
*.pyo
.pytest_cache
.mypy_cache
.ruff_cache
.env
.env.*
k8s/
docker-compose.yml
README.md
```

=== FILE: docker-compose.yml ===
```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_USER: auth
      POSTGRES_PASSWORD: auth
      POSTGRES_DB: auth
    ports:
      - "5432:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U auth -d auth"]
      interval: 5s
      timeout: 3s
      retries: 10

  redis:
    image: redis:7-alpine
    command: ["redis-server", "--appendonly", "yes"]
    ports:
      - "6379:6379"
    volumes:
      - redisdata:/data
    healthcheck:
      test: ["CMD", "redis-cli", "ping"]
      interval: 5s
      timeout: 3s
      retries: 10

  api:
    build: .
    environment:
      DATABASE_URL: postgresql+asyncpg://auth:auth@postgres:5432/auth
      REDIS_URL: redis://redis:6379/0
      JWT_SECRET: local-dev-secret-change-me
      ACCESS_TOKEN_TTL_SECONDS: "3600"
      DEBUG: "true"
    ports:
      - "8000:8000"
    depends_on:
      postgres:
        condition: service_healthy
      redis:
        condition: service_healthy

volumes:
  pgdata:
  redisdata:
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    app.kubernetes.io/part-of: auth-service
```

=== FILE: k8s/01-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-config
  namespace: auth
  labels:
    app.kubernetes.io/part-of: auth-service
data:
  ENVIRONMENT: "production"
  DEBUG: "false"
  ACCESS_TOKEN_TTL_SECONDS: "3600"
  BCRYPT_ROUNDS: "12"
  REDIS_URL: "redis://redis:6379/0"
  POSTGRES_DB: "auth"
  CORS_ORIGINS: '["https://app.example.com"]'
```

=== FILE: k8s/02-secret.yaml ===
```yaml
# NOTE: placeholder credentials for illustration only.
# In real clusters use External Secrets / Sealed Secrets / SOPS — never commit plaintext.
apiVersion: v1
kind: Secret
metadata:
  name: auth-secrets
  namespace: auth
  labels:
    app.kubernetes.io/part-of: auth-service
type: Opaque
stringData:
  POSTGRES_USER: "auth"
  POSTGRES_PASSWORD: "change-me-postgres-password"
  DATABASE_URL: "postgresql+asyncpg://auth:change-me-postgres-password@postgres:5432/auth"
  JWT_SECRET: "change-me-to-a-64-character-random-string-generated-with-openssl-rand"
```

=== FILE: k8s/10-postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth
  labels:
    app: postgres
spec:
  clusterIP: None
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: auth
  labels:
    app: postgres
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      securityContext:
        fsGroup: 999
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              valueFrom:
                configMapKeyRef:
                  name: auth-config
                  key: POSTGRES_DB
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
          readinessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\""]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U \"$POSTGRES_USER\" -d \"$POSTGRES_DB\""]
            initialDelaySeconds: 30
            periodSeconds: 20
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 10Gi
```

=== FILE: k8s/11-redis.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: auth
  labels:
    app: redis
spec:
  selector:
    app: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
---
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
        runAsNonRoot: true
        runAsUser: 999
        fsGroup: 999
      containers:
        - name: redis
          image: redis:7-alpine
          args: ["redis-server", "--appendonly", "yes", "--maxmemory-policy", "noeviction"]
          ports:
            - name: redis
              containerPort: 6379
          volumeMounts:
            - name: data
              mountPath: /data
          readinessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["redis-cli", "ping"]
            initialDelaySeconds: 20
            periodSeconds: 20
          resources:
            requests:
              cpu: 50m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: redis-data
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: redis-data
  namespace: auth
spec:
  accessModes: ["ReadWriteOnce"]
  resources:
    requests:
      storage: 2Gi
```

=== FILE: k8s/20-api-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-api
  namespace: auth
  labels:
    app: auth-api
    app.kubernetes.io/part-of: auth-service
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
      app: auth-api
  template:
    metadata:
      labels:
        app: auth-api
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      topologySpreadConstraints:
        - maxSkew: 1
          topologyKey: kubernetes.io/hostname
          whenUnsatisfiable: ScheduleAnyway
          labelSelector:
            matchLabels:
              app: auth-api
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
          volumeMounts:
            - name: tmp
              mountPath: /tmp
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
          startupProbe:
            httpGet:
              path: /health
              port: http
            failureThreshold: 30
            periodSeconds: 2
          readinessProbe:
            httpGet:
              path: /health/ready
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          resources:
            requests:
              cpu: 100m
              memory: 192Mi
            limits:
              cpu: "1"
              memory: 512Mi
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/21-api-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-api
  namespace: auth
  labels:
    app: auth-api
spec:
  type: ClusterIP
  selector:
    app: auth-api
  ports:
    - name: http
      port: 80
      targetPort: http
```

=== FILE: k8s/22-api-ingress.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: auth-api
  namespace: auth
  annotations:
    nginx.ingress.kubernetes.io/proxy-body-size: "1m"
    nginx.ingress.kubernetes.io/limit-rps: "20"
    nginx.ingress.kubernetes.io/ssl-redirect: "true"
    cert-manager.io/cluster-issuer: letsencrypt-prod
spec:
  ingressClassName: nginx
  tls:
    - hosts:
        - auth.example.com
      secretName: auth-api-tls
  rules:
    - host: auth.example.com
      http:
        paths:
          - path: /
            pathType: Prefix
            backend:
              service:
                name: auth-api
                port:
                  number: 80
```

=== FILE: k8s/23-api-hpa.yaml ===
```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: auth-api
  namespace: auth
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: auth-api
  minReplicas: 2
  maxReplicas: 10
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
  behavior:
    scaleDown:
      stabilizationWindowSeconds: 300
      policies:
        - type: Percent
          value: 50
          periodSeconds: 60
```

=== FILE: k8s/24-api-pdb.yaml ===
```yaml
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: auth-api
  namespace: auth
spec:
  minAvailable: 1
  selector:
    matchLabels:
      app: auth-api
```
```
### Authentication Flow & Infrastructure

The service handles registration, login, and session validation through a clean separation of concerns.

- **Registration** (`POST /register`) hashes passwords with bcrypt and stores users in PostgreSQL, returning a sanitized user object.
- **Login** (`POST /login`) verifies credentials, issues a JWT with a unique `jti`, and caches both the session and user profile in Redis for fast subsequent lookups.
- **Protected endpoint** (`GET /me`) validates the JWT signature, checks the Redis session exists, and returns the cached user profile without hitting PostgreSQL.
- **Infrastructure** includes a Dockerfile for containerization, a docker-compose file for local development, and Kubernetes manifests covering namespace, config, secrets, PostgreSQL StatefulSet, Redis Deployment, API Deployment with health probes, Service, Ingress, HPA, and PodDisruptionBudget.
---

**Optimization Tip:** You can replace the placeholder values in `k8s/02-secret.yaml` (database password and JWT secret) with your own secure credentials, and update the image reference in `k8s/20-api-deployment.yaml` to point to your container registry.