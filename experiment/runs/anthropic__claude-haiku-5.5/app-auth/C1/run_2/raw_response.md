=== FILE: app/__init__.py ===
```python
```

=== FILE: app/config.py ===
```python
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    log_level: str = "INFO"

    # PostgreSQL, e.g. postgresql+asyncpg://user:pass@host:5432/authdb
    database_url: str
    db_pool_size: int = 10
    db_max_overflow: int = 20

    # Redis, e.g. redis://:password@host:6379/0
    redis_url: str = "redis://localhost:6379/0"

    # JWT
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_ttl_seconds: int = 900  # also the Redis session TTL

    # Caching
    user_cache_ttl_seconds: int = 300

    # Dev convenience. In production use Alembic migrations instead.
    create_tables: bool = False

    @field_validator("jwt_algorithm")
    @classmethod
    def _check_alg(cls, v: str) -> str:
        if v not in {"HS256", "HS384", "HS512"}:
            raise ValueError("Only HMAC algorithms are supported")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()

engine = create_async_engine(
    _settings.database_url,
    pool_size=_settings.db_pool_size,
    max_overflow=_settings.db_max_overflow,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session
```

=== FILE: app/models.py ===
```python
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: app/schemas.py ===
```python
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)

    @field_validator("password")
    @classmethod
    def _bcrypt_limit(cls, v: str) -> str:
        # bcrypt only uses the first 72 bytes; reject rather than silently truncate.
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Password must be at most 72 bytes when UTF-8 encoded")
        return v


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str | None
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
```

=== FILE: app/security.py ===
```python
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from app.config import get_settings

# Used to equalize timing when a login email does not exist.
_DUMMY_HASH = bcrypt.hashpw(b"timing-equalizer", bcrypt.gensalt(rounds=12)).decode()


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def dummy_verify(password: str) -> None:
    verify_password(password, _DUMMY_HASH)


def create_access_token(user_id: uuid.UUID, session_id: str) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "sid": session_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=settings.access_token_ttl_seconds)).timestamp()),
        "iss": settings.app_name,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
        issuer=settings.app_name,
        options={"require": ["exp", "iat", "sub", "sid", "iss"]},
    )
```

=== FILE: app/cache.py ===
```python
import json
from typing import Any

from redis.asyncio import Redis

SESSION_PREFIX = "session:"
USER_PREFIX = "user:"


async def store_session(redis: Redis, session_id: str, user_id: str, ttl: int) -> None:
    await redis.set(f"{SESSION_PREFIX}{session_id}", user_id, ex=ttl)


async def get_session_user_id(redis: Redis, session_id: str) -> str | None:
    return await redis.get(f"{SESSION_PREFIX}{session_id}")


async def get_cached_user(redis: Redis, user_id: str) -> dict[str, Any] | None:
    raw = await redis.get(f"{USER_PREFIX}{user_id}")
    return json.loads(raw) if raw else None


async def cache_user(redis: Redis, user_id: str, data: dict[str, Any], ttl: int) -> None:
    await redis.set(f"{USER_PREFIX}{user_id}", json.dumps(data), ex=ttl)


async def invalidate_user(redis: Redis, user_id: str) -> None:
    await redis.delete(f"{USER_PREFIX}{user_id}")
```

=== FILE: app/deps.py ===
```python
import uuid

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import cache_user, get_cached_user, get_session_user_id
from app.config import get_settings
from app.database import get_db
from app.models import User
from app.schemas import UserOut
from app.security import decode_access_token

_bearer = HTTPBearer(auto_error=False)


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> UserOut:
    if creds is None or creds.scheme.lower() != "bearer":
        raise _unauthorized()

    # 1. Verify JWT signature, expiry, issuer.
    try:
        claims = decode_access_token(creds.credentials)
    except jwt.PyJWTError:
        raise _unauthorized()

    user_id: str = claims["sub"]
    session_id: str = claims["sid"]

    # 2. Verify the server-side session still exists (enables revocation).
    session_user = await get_session_user_id(redis, session_id)
    if session_user is None or session_user != user_id:
        raise _unauthorized()

    # 3. Serve user profile from cache when possible.
    cached = await get_cached_user(redis, user_id)
    if cached is not None:
        if not cached.get("is_active", False):
            raise _unauthorized()
        return UserOut(**cached)

    # 4. Cache miss: load from PostgreSQL and repopulate cache.
    user = await db.get(User, uuid.UUID(user_id))
    if user is None or not user.is_active:
        raise _unauthorized()

    out = UserOut.model_validate(user)
    await cache_user(
        redis,
        user_id,
        out.model_dump(mode="json"),
        ttl=get_settings().user_cache_ttl_seconds,
    )
    return out
```

=== FILE: app/routes.py ===
```python
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.cache import store_session
from app.config import get_settings
from app.database import get_db
from app.deps import get_current_user, get_redis
from app.models import User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import (
    create_access_token,
    dummy_verify,
    hash_password,
    verify_password,
)

router = APIRouter(tags=["auth"])

INVALID_CREDENTIALS = "Invalid email or password"


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)) -> UserOut:
    email = body.email.lower()

    exists = await db.scalar(select(User.id).where(User.email == email))
    if exists is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    user = User(
        email=email,
        full_name=body.full_name,
        password_hash=await run_in_threadpool(hash_password, body.password),
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        # Lost a race with a concurrent registration for the same email.
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenResponse)
async def login(
    body: LoginRequest,
    db: AsyncSession = Depends(get_db),
    redis: Redis = Depends(get_redis),
) -> TokenResponse:
    email = body.email.lower()
    user = await db.scalar(select(User).where(User.email == email))

    if user is None:
        # Spend comparable time to avoid user enumeration via timing.
        await run_in_threadpool(dummy_verify, body.password)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, INVALID_CREDENTIALS)

    password_ok = await run_in_threadpool(verify_password, body.password, user.password_hash)
    if not password_ok:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, INVALID_CREDENTIALS)

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Account is disabled")

    settings = get_settings()
    session_id = uuid.uuid4().hex
    await store_session(
        redis,
        session_id,
        str(user.id),
        ttl=settings.access_token_ttl_seconds,
    )

    token = create_access_token(user.id, session_id)
    return TokenResponse(access_token=token, expires_in=settings.access_token_ttl_seconds)


@router.get("/me", response_model=UserOut)
async def me(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    return current_user
```

=== FILE: app/main.py ===
```python
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import models  # noqa: F401  (register models with metadata)
from app.config import get_settings
from app.database import Base, engine, get_db
from app.routes import router as auth_router

settings = get_settings()
logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.warning("create_all executed; use Alembic migrations in production")

    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2)
    await redis.ping()
    app.state.redis = redis
    logger.info("Connected to Redis")

    yield

    await redis.aclose()
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.include_router(auth_router)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(db: AsyncSession = Depends(get_db)) -> dict:
    from app.deps import get_redis  # local import keeps module graph simple
    from fastapi import Request  # noqa: F401

    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable")

    try:
        await app.state.redis.ping()
    except Exception:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "redis unavailable")

    return {"status": "ready"}
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
SQLAlchemy==2.0.35
asyncpg==0.29.0
redis==5.0.8
pydantic==2.9.2
pydantic-settings==2.5.2
email-validator==2.2.0
PyJWT==2.9.0
bcrypt==4.2.0
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Non-root user with a fixed UID so Kubernetes runAsNonRoot can verify it.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001:10001
EXPOSE 8000

# Workers are scaled by replica count in Kubernetes; one worker per container.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--no-server-header"]
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
data:
  APP_NAME: "auth-service"
  LOG_LEVEL: "INFO"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  USER_CACHE_TTL_SECONDS: "300"
  DB_POOL_SIZE: "10"
  DB_MAX_OVERFLOW: "20"
  # Set to "false" once schema is managed by Alembic.
  CREATE_TABLES: "true"
```

=== FILE: k8s/secret.yaml ===
```yaml
# Placeholder only. Do not commit real values.
# In production, populate via External Secrets Operator, Sealed Secrets, or Vault.
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
type: Opaque
stringData:
  DATABASE_URL: "postgresql+asyncpg://auth:CHANGE_ME@postgres.auth.svc.cluster.local:5432/authdb"
  REDIS_URL: "redis://:CHANGE_ME@redis.auth.svc.cluster.local:6379/0"
  JWT_SECRET: "CHANGE_ME_TO_A_RANDOM_STRING_AT_LEAST_32_CHARS_LONG"
```

=== FILE: k8s/deployment.yaml ===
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
    spec:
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
          image: registry.example.com/auth-service:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: auth-service-config
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: DATABASE_URL
            - name: REDIS_URL
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: REDIS_URL
            - name: JWT_SECRET
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: JWT_SECRET
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            failureThreshold: 3
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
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

=== FILE: k8s/service.yaml ===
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

=== FILE: k8s/hpa.yaml ===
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
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
```

---

## Notes

**Architecture**
- **PostgreSQL** is the source of truth for users (bcrypt password hashes, email unique constraint).
- **Redis** stores two kinds of short-lived data: `session:<sid>` → user id (TTL = token lifetime, enables revocation), and `user:<id>` → profile JSON (cache, TTL configurable).
- **JWTs** (HS256) carry `sub`, `sid`, `iat`, `exp`, `iss`. `GET /me` verifies the signature and then confirms the session exists in Redis, so deleting a session key revokes access immediately.

**Before running**
- Provision PostgreSQL and Redis. The manifests assume them at `*.auth.svc.cluster.local`; adjust `k8s/secret.yaml` accordingly.
- Replace every `CHANGE_ME` value and generate a real JWT secret (e.g. `openssl rand -base64 48`).
- Build and push the image: `docker build -t registry.example.com/auth-service:1.0.0 . && docker push ...`.
- Apply: `kubectl apply -f k8s/`.

**Known limitations to address for production**
- `CREATE_TABLES=true` runs `create_all` on startup, which is fine for bootstrapping. Replace it with Alembic migrations.
- There is no logout endpoint or rate limiting on `/login`. Both are straightforward to add; a logout would delete the `session:<sid>` key.
- Disabling a user invalidates the cache only on the next cache miss (up to `USER_CACHE_TTL_SECONDS`). Call `invalidate_user` from any admin path that changes accounts.
- Use TLS at the ingress and rotate `JWT_SECRET` with a key-id scheme if you need zero-downtime rotation.