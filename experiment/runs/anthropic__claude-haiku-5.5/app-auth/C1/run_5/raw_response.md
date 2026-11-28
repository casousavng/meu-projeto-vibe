=== FILE: requirements.txt ===

```text
fastapi==0.115.0
uvicorn[standard]==0.30.6
sqlalchemy==2.0.35
asyncpg==0.29.0
redis==5.1.1
pydantic==2.9.2
pydantic-settings==2.5.2
email-validator==2.2.0
bcrypt==4.2.0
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
 && useradd --system --uid 10001 --gid app --home /app --shell /usr/sbin/nologin app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

USER 10001:10001
EXPOSE 8000

# WEB_CONCURRENCY (env) controls uvicorn worker count; default is 1.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
```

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

    # Opaque session token lifetime (Redis TTL)
    session_ttl_seconds: int = 3600
    # Cached user-profile lifetime (Redis TTL)
    user_cache_ttl_seconds: int = 300

    bcrypt_rounds: int = 12

    db_pool_size: int = 10
    db_max_overflow: int = 10


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/database.py ===

```python
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings

settings = get_settings()


class Base(DeclarativeBase):
    pass


engine = create_async_engine(
    settings.database_url,
    pool_size=settings.db_pool_size,
    max_overflow=settings.db_max_overflow,
    pool_pre_ping=True,
)

SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


DbSession = Annotated[AsyncSession, Depends(get_db)]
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

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
```

=== FILE: app/schemas.py ===

```python
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field


def _check_bcrypt_length(value: str) -> str:
    # bcrypt only considers the first 72 bytes; reject longer inputs explicitly
    # instead of silently truncating or raising a 500 inside the hasher.
    if len(value.encode("utf-8")) > 72:
        raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
    return value


RegisterPassword = Annotated[
    str,
    Field(min_length=8, max_length=72),
    AfterValidator(_check_bcrypt_length),
]

LoginPassword = Annotated[
    str,
    Field(min_length=1, max_length=72),
    AfterValidator(_check_bcrypt_length),
]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: RegisterPassword


class LoginRequest(BaseModel):
    email: EmailStr
    password: LoginPassword


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    is_active: bool
    created_at: datetime
```

=== FILE: app/security.py ===

```python
import asyncio
import hashlib
import secrets

import bcrypt

from app.config import get_settings


def _hash_sync(password: str) -> str:
    rounds = get_settings().bcrypt_rounds
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=rounds)).decode("utf-8")


def _verify_sync(password: str, hashed: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


async def hash_password(password: str) -> str:
    # bcrypt is CPU-bound; keep it off the event loop.
    return await asyncio.to_thread(_hash_sync, password)


async def verify_password(password: str, hashed: str) -> bool:
    return await asyncio.to_thread(_verify_sync, password, hashed)


# Used to equalize response timing when the email does not exist,
# preventing account enumeration via timing differences.
DUMMY_HASH = bcrypt.hashpw(b"dummy-password", bcrypt.gensalt(rounds=12)).decode("utf-8")


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    # Only hashes of tokens are stored in Redis, so a Redis dump cannot be replayed.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
```

=== FILE: app/cache.py ===

```python
from redis.asyncio import Redis

from app.config import get_settings
from app.security import token_hash

settings = get_settings()

redis_client: Redis = Redis.from_url(
    settings.redis_url,
    decode_responses=True,
    socket_connect_timeout=2,
    socket_timeout=2,
    health_check_interval=30,
)

SESSION_PREFIX = "auth:session:"
USER_PREFIX = "auth:user:"


async def store_session(token: str, user_id: str, ttl: int) -> None:
    await redis_client.set(SESSION_PREFIX + token_hash(token), user_id, ex=ttl)


async def get_session_user_id(token: str) -> str | None:
    return await redis_client.get(SESSION_PREFIX + token_hash(token))


async def get_cached_user(user_id: str) -> str | None:
    return await redis_client.get(USER_PREFIX + user_id)


async def cache_user(user_id: str, payload_json: str, ttl: int) -> None:
    await redis_client.set(USER_PREFIX + user_id, payload_json, ex=ttl)


async def invalidate_user(user_id: str) -> None:
    await redis_client.delete(USER_PREFIX + user_id)


async def close() -> None:
    await redis_client.aclose()
```

=== FILE: app/dependencies.py ===

```python
import uuid
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app import cache
from app.config import get_settings
from app.database import DbSession
from app.models import User
from app.schemas import UserOut

bearer_scheme = HTTPBearer(auto_error=False)
settings = get_settings()


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(
    db: DbSession,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserOut:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    # 1. Resolve token -> user_id via Redis session store.
    user_id = await cache.get_session_user_id(credentials.credentials)
    if user_id is None:
        raise _unauthorized()

    # 2. Try the cached user profile.
    cached = await cache.get_cached_user(user_id)
    if cached is not None:
        user = UserOut.model_validate_json(cached)
        if not user.is_active:
            raise _unauthorized()
        return user

    # 3. Cache miss: load from PostgreSQL and populate the cache.
    result = await db.execute(select(User).where(User.id == uuid.UUID(user_id)))
    db_user = result.scalar_one_or_none()
    if db_user is None or not db_user.is_active:
        raise _unauthorized()

    user = UserOut.model_validate(db_user)
    await cache.cache_user(
        user_id, user.model_dump_json(), settings.user_cache_ttl_seconds
    )
    return user


CurrentUser = Annotated[UserOut, Depends(get_current_user)]
```

=== FILE: app/routes.py ===

```python
import logging

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import cache
from app.config import get_settings
from app.database import DbSession
from app.dependencies import CurrentUser
from app.models import User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import DUMMY_HASH, generate_token, hash_password, verify_password

logger = logging.getLogger(__name__)
router = APIRouter()
settings = get_settings()


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, db: DbSession) -> UserOut:
    email = str(body.email).lower()
    user = User(email=email, hashed_password=await hash_password(body.password))
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, db: DbSession) -> TokenResponse:
    email = str(body.email).lower()
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    if user is None:
        # Burn comparable CPU time to avoid revealing which emails exist.
        await verify_password(body.password, DUMMY_HASH)
        raise _invalid_credentials()

    password_ok = await verify_password(body.password, user.hashed_password)
    if not password_ok or not user.is_active:
        raise _invalid_credentials()

    token = generate_token()
    await cache.store_session(token, str(user.id), settings.session_ttl_seconds)
    logger.info("login user_id=%s", user.id)

    return TokenResponse(access_token=token, expires_in=settings.session_ttl_seconds)


@router.get("/me", response_model=UserOut)
async def me(current_user: CurrentUser) -> UserOut:
    return current_user
```

=== FILE: app/main.py ===

```python
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text

from app import cache
from app.config import get_settings
from app.database import Base, engine
from app.routes import router as auth_router

settings = get_settings()
logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # NOTE: create_all is convenient for bootstrapping. In production, run
    # Alembic migrations as a separate Job instead, to avoid races between replicas.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await cache.redis_client.ping()
    yield
    await cache.close()
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.include_router(auth_router)


@app.exception_handler(RedisError)
async def redis_error_handler(request: Request, exc: RedisError) -> JSONResponse:
    logging.getLogger(__name__).error("redis error: %s", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Session store unavailable"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict:
    """Readiness: dependencies are reachable."""
    try:
        await cache.redis_client.ping()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"dependency unavailable: {type(exc).__name__}",
        )
    return {"status": "ready"}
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
  SESSION_TTL_SECONDS: "3600"
  USER_CACHE_TTL_SECONDS: "300"
  BCRYPT_ROUNDS: "12"
  DB_POOL_SIZE: "10"
  DB_MAX_OVERFLOW: "10"
  WEB_CONCURRENCY: "1"
```

=== FILE: k8s/secret.yaml ===

```yaml
# Replace placeholder values. In production, source this from
# External Secrets Operator, Sealed Secrets, or your cloud secret manager
# rather than committing credentials to git.
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
type: Opaque
stringData:
  DATABASE_URL: "postgresql+asyncpg://auth:CHANGE_ME@postgres.auth.svc.cluster.local:5432/auth"
  REDIS_URL: "redis://redis.auth.svc.cluster.local:6379/0"
```

=== FILE: k8s/deployment.yaml ===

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
      maxUnavailable: 0
      maxSurge: 1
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
        seccompProfile:
          type: RuntimeDefault
      terminationGracePeriodSeconds: 30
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
    app: auth-service
spec:
  type: ClusterIP
  selector:
    app: auth-service
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

---

## Usage notes

**Run locally:**
```bash
docker build -t auth-service:dev .
docker run --rm -p 8000:8000 -e DATABASE_URL=... -e REDIS_URL=... auth-service:dev
```

**Example flow:**
```bash
curl -X POST localhost:8000/register -H 'Content-Type: application/json' \
  -d '{"email":"a@example.com","password":"correct-horse"}'

TOKEN=$(curl -s -X POST localhost:8000/login -H 'Content-Type: application/json' \
  -d '{"email":"a@example.com","password":"correct-horse"}' | jq -r .access_token)

curl localhost:8000/me -H "Authorization: Bearer $TOKEN"
```

**Design points:**
- Passwords are hashed with bcrypt in a worker thread. Login performs a dummy hash check for unknown emails to reduce user enumeration via timing.
- Session tokens are opaque random values. Redis stores only a SHA-256 of each token, with a TTL equal to `SESSION_TTL_SECONDS`.
- `/me` is cache-aside: the user profile is cached in Redis, and PostgreSQL is queried only on a miss.
- Disabling a user takes effect once the cached profile expires (`USER_CACHE_TTL_SECONDS`). Call `cache.invalidate_user` from an admin path to make it immediate.
- The schema is created on startup for simplicity. For production, move this to an Alembic migration Job.
- PostgreSQL and Redis are assumed to be provided (for example, managed services). Their URLs are set in the Secret.