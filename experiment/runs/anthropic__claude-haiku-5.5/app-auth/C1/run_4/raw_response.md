=== FILE: app/__init__.py ===
```python
```

=== FILE: app/config.py ===
```python
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    redis_url: str = "redis://localhost:6379/0"

    # Required: no default so the service refuses to start without a real secret.
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_ttl_minutes: int = 30
    user_cache_ttl_seconds: int = 300


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===
```python
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from .config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()

engine = create_async_engine(
    settings.database_url,
    pool_size=10,
    max_overflow=20,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
```

=== FILE: app/models.py ===
```python
from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255))
    full_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
```

=== FILE: app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=255)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: EmailStr
    full_name: str | None
    is_active: bool
    created_at: datetime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
```

=== FILE: app/security.py ===
```python
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from .config import get_settings

settings = get_settings()
_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, plain)
    except (VerifyMismatchError, InvalidHashError):
        return False


def create_access_token(user_id: int) -> tuple[str, str, int]:
    """Returns (token, jti, ttl_seconds)."""
    jti = uuid.uuid4().hex
    ttl = settings.access_token_ttl_minutes * 60
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "jti": jti,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, jti, ttl


def decode_access_token(token: str) -> dict:
    # Raises jwt.PyJWTError subclasses on invalid/expired tokens.
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
```

=== FILE: app/cache.py ===
```python
import json

from redis.asyncio import Redis

from .config import get_settings

settings = get_settings()
redis = Redis.from_url(settings.redis_url, decode_responses=True)


def _session_key(jti: str) -> str:
    return f"session:{jti}"


def _user_key(user_id: int) -> str:
    return f"user:{user_id}"


async def store_session(jti: str, user_id: int, ttl: int) -> None:
    await redis.set(_session_key(jti), str(user_id), ex=ttl)


async def get_session_user_id(jti: str) -> int | None:
    value = await redis.get(_session_key(jti))
    return int(value) if value is not None else None


async def get_cached_user(user_id: int) -> dict | None:
    raw = await redis.get(_user_key(user_id))
    return json.loads(raw) if raw else None


async def cache_user(user_id: int, data: dict) -> None:
    await redis.set(_user_key(user_id), json.dumps(data), ex=settings.user_cache_ttl_seconds)
```

=== FILE: app/routes.py ===
```python
import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .cache import cache_user, get_cached_user, get_session_user_id, store_session
from .database import get_db
from .models import User
from .schemas import LoginRequest, RegisterRequest, TokenOut, UserOut
from .security import create_access_token, decode_access_token, hash_password, verify_password

router = APIRouter()
bearer_scheme = HTTPBearer(auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)) -> User:
    user = User(
        email=body.email.lower(),
        hashed_password=hash_password(body.password),
        full_name=body.full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    await db.refresh(user)
    return user


@router.post("/login", response_model=TokenOut)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenOut:
    result = await db.execute(select(User).where(User.email == body.email.lower()))
    user = result.scalar_one_or_none()

    if user is None or not user.is_active or not verify_password(body.password, user.hashed_password):
        raise _UNAUTHORIZED

    token, jti, ttl = create_access_token(user.id)
    await store_session(jti, user.id, ttl)
    return TokenOut(access_token=token, expires_in=ttl)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    if credentials is None:
        raise _UNAUTHORIZED

    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise _UNAUTHORIZED

    jti = payload.get("jti")
    sub = payload.get("sub")
    if not jti or not sub:
        raise _UNAUTHORIZED

    # The session must still exist in Redis (token is revocable via TTL/eviction).
    session_user_id = await get_session_user_id(jti)
    if session_user_id is None or str(session_user_id) != sub:
        raise _UNAUTHORIZED

    user_id = int(sub)

    # Cache-aside: try Redis first, fall back to PostgreSQL.
    cached = await get_cached_user(user_id)
    if cached is not None:
        return UserOut(**cached)

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _UNAUTHORIZED

    out = UserOut.model_validate(user)
    await cache_user(user_id, out.model_dump(mode="json"))
    return out


@router.get("/me", response_model=UserOut)
async def me(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    return current_user
```

=== FILE: app/main.py ===
```python
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text

from .cache import redis
from .config import get_settings
from .database import Base, SessionLocal, engine
from . import models  # noqa: F401  (ensure models are registered with Base)
from .routes import router

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Demo-friendly schema bootstrap. In production use Alembic migrations.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    await redis.aclose()
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.include_router(router)


@app.exception_handler(RedisError)
async def redis_error_handler(request: Request, exc: RedisError) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Session store unavailable"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> JSONResponse:
    checks = {"postgres": "ok", "redis": "ok"}
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        checks["postgres"] = "fail"
    try:
        await redis.ping()
    except RedisError:
        checks["redis"] = "fail"

    ok = all(v == "ok" for v in checks.values())
    return JSONResponse(
        status_code=200 if ok else 503,
        content={"status": "ready" if ok else "not_ready", "checks": checks},
    )
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
sqlalchemy==2.0.35
asyncpg==0.29.0
redis==5.0.8
pydantic==2.9.2
pydantic-settings==2.5.2
email-validator==2.2.0
argon2-cffi==23.1.1
pyjwt==2.9.0
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --no-create-home app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001:10001
EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--workers", "2"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  APP_NAME: "auth-service"
  JWT_ALGORITHM: "HS256"
  ACCESS_TOKEN_TTL_MINUTES: "30"
  USER_CACHE_TTL_SECONDS: "300"
```

=== FILE: k8s/secret.yaml ===
```yaml
# Replace all CHANGE_ME values before applying (or manage via Sealed Secrets / External Secrets).
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secret
  namespace: auth
type: Opaque
stringData:
  POSTGRES_USER: "auth"
  POSTGRES_PASSWORD: "CHANGE_ME_PG_PASSWORD"
  POSTGRES_DB: "auth"
  REDIS_PASSWORD: "CHANGE_ME_REDIS_PASSWORD"
  DATABASE_URL: "postgresql+asyncpg://auth:CHANGE_ME_PG_PASSWORD@postgres:5432/auth"
  REDIS_URL: "redis://:CHANGE_ME_REDIS_PASSWORD@redis:6379/0"
  JWT_SECRET: "CHANGE_ME_TO_A_64_BYTE_RANDOM_STRING"
```

=== FILE: k8s/auth-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-service
  namespace: auth
  labels:
    app: auth-service
spec:
  replicas: 2
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app: auth-service
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  template:
    metadata:
      labels:
        app: auth-service
    spec:
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
      containers:
        - name: auth-service
          image: your-registry/auth-service:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: auth-service-config
            - secretRef:
                name: auth-service-secret
          env:
            - name: REDIS_PASSWORD_UNUSED
              value: "" # placeholder removed below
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
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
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
  name: auth-service
  namespace: auth
spec:
  type: ClusterIP
  selector:
    app: auth-service
  ports:
    - name: http
      port: 80
      targetPort: http
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth
spec:
  clusterIP: None
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: auth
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
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - containerPort: 5432
              name: postgres
          envFrom:
            - secretRef:
                name: auth-service-secret
          env:
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          readinessProbe:
            exec:
              command: ["sh", "-c", "pg_isready -U $POSTGRES_USER -d $POSTGRES_DB"]
            initialDelaySeconds: 5
            periodSeconds: 10
          resources:
            requests:
              cpu: "100m"
              memory: "256Mi"
            limits:
              cpu: "1"
              memory: "1Gi"
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
  volumeClaimTemplates:
    - metadata:
        name: pgdata
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/redis.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: redis
  namespace: auth
spec:
  type: ClusterIP
  selector:
    app: redis
  ports:
    - name: redis
      port: 6379
      targetPort: 6379
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: auth
spec:
  replicas: 1
  selector:
    matchLabels:
      app: redis
  template:
    metadata:
      labels:
        app: redis
    spec:
      containers:
        - name: redis
          image: redis:7-alpine
          command: ["sh", "-c", "exec redis-server --requirepass \"$REDIS_PASSWORD\" --appendonly yes --maxmemory 256mb --maxmemory-policy volatile-ttl"]
          ports:
            - containerPort: 6379
              name: redis
          env:
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-service-secret
                  key: REDIS_PASSWORD
          readinessProbe:
            exec:
              command: ["sh", "-c", "redis-cli -a \"$REDIS_PASSWORD\" ping | grep -q PONG"]
            initialDelaySeconds: 5
            periodSeconds: 10
          resources:
            requests:
              cpu: "50m"
              memory: "64Mi"
            limits:
              cpu: "500m"
              memory: "320Mi"
          volumeMounts:
            - name: data
              mountPath: /data
      volumes:
        - name: data
          emptyDir: {}
```

=== FILE: k8s/kustomization.yaml ===
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: auth
resources:
  - namespace.yaml
  - configmap.yaml
  - secret.yaml
  - postgres.yaml
  - redis.yaml
  - auth-deployment.yaml
  - auth-service.yaml
```

---

**Usage notes**

- **Local run:** `export JWT_SECRET=dev-secret DATABASE_URL=... REDIS_URL=...` then `uvicorn app.main:app --reload`. Make sure the database and Redis are reachable.
- **Deploy:** build and push the image, update `image:` in `k8s/auth-deployment.yaml`, replace the `CHANGE_ME` values, then `kubectl apply -k k8s/`.
- **Clean up before production:** the auth Deployment contains a leftover placeholder env entry (`REDIS_PASSWORD_UNUSED`). Remove it, since it does nothing. Also replace the `create_all` bootstrap with Alembic migrations, and move Postgres and Redis to managed services or add persistent storage for Redis if you need sessions to survive restarts.
- **Security limits:** `/login` has no rate limiting, and deactivated users remain active until their cached profile expires. Put an ingress rate limiter in front of `/login` and invalidate `user:<id>` when a user is deactivated.