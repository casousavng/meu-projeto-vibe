=== FILE: requirements.txt ===
```text
fastapi==0.115.12
starlette==0.46.1
uvicorn==0.34.0
h11==0.16.0
pydantic==2.10.6
pydantic-settings==2.8.1
email-validator==2.2.0
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
argon2-cffi==23.1.0
```

=== FILE: Dockerfile ===
```dockerfile
FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/* && \
    python -m venv /opt/venv

ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: app/__init__.py ===
```python
"""FastAPI authentication microservice package."""
```

=== FILE: app/config.py ===
```python
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=True,
        extra="ignore",
    )

    POSTGRES_HOST: str
    POSTGRES_PORT: int = Field(default=5432, ge=1, le=65535)
    POSTGRES_DB: str
    POSTGRES_USER: str
    POSTGRES_PASSWORD: str
    POSTGRES_SSL_MODE: str = "prefer"

    REDIS_HOST: str
    REDIS_PORT: int = Field(default=6379, ge=1, le=65535)
    REDIS_PASSWORD: str
    REDIS_SSL: bool = False

    JWT_SECRET_KEY: str
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=30, ge=1, le=1440)
    USER_CACHE_TTL_SECONDS: int = Field(default=300, ge=10, le=3600)

    @field_validator("POSTGRES_PASSWORD", "REDIS_PASSWORD")
    @classmethod
    def validate_non_empty_secret(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("Required secret environment variable must not be empty")
        return value

    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def validate_jwt_secret_strength(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters long")
        return value

    @field_validator("JWT_ALGORITHM")
    @classmethod
    def validate_jwt_algorithm(cls, value: str) -> str:
        allowed = {"HS256", "HS384", "HS512"}
        if value not in allowed:
            raise ValueError(f"JWT_ALGORITHM must be one of {sorted(allowed)}")
        return value


def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/db.py ===
```python
from typing import Any
from uuid import UUID

import asyncpg

from app.config import Settings

CREATE_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

SELECT_USER_BY_EMAIL_SQL = """
SELECT id, email, full_name, password_hash, is_active, created_at
FROM users
WHERE email = $1;
"""

SELECT_USER_BY_ID_SQL = """
SELECT id, email, full_name, is_active, created_at
FROM users
WHERE id = $1;
"""

INSERT_USER_SQL = """
INSERT INTO users (id, email, full_name, password_hash)
VALUES ($1, $2, $3, $4)
RETURNING id, email, full_name, is_active, created_at;
"""


async def create_db_pool(settings: Settings) -> asyncpg.Pool:
    ssl_param: str | bool = settings.POSTGRES_SSL_MODE
    if settings.POSTGRES_SSL_MODE == "disable":
        ssl_param = False

    pool = await asyncpg.create_pool(
        host=settings.POSTGRES_HOST,
        port=settings.POSTGRES_PORT,
        database=settings.POSTGRES_DB,
        user=settings.POSTGRES_USER,
        password=settings.POSTGRES_PASSWORD,
        ssl=ssl_param,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )
    return pool


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(CREATE_USERS_TABLE_SQL)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(SELECT_USER_BY_EMAIL_SQL, email)
        return dict(row) if row is not None else None


async def get_user_by_id(pool: asyncpg.Pool, user_id: UUID) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(SELECT_USER_BY_ID_SQL, user_id)
        return dict(row) if row is not None else None


async def create_user(
    pool: asyncpg.Pool,
    user_id: UUID,
    email: str,
    full_name: str,
    password_hash: str,
) -> dict[str, Any]:
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            INSERT_USER_SQL,
            user_id,
            email,
            full_name,
            password_hash,
        )
        return dict(row)
```

=== FILE: app/redis_client.py ===
```python
import json
from typing import Any
from uuid import UUID

import redis.asyncio as redis

from app.config import Settings


def create_redis_client(settings: Settings) -> redis.Redis:
    return redis.Redis(
        host=settings.REDIS_HOST,
        port=settings.REDIS_PORT,
        password=settings.REDIS_PASSWORD,
        ssl=settings.REDIS_SSL,
        decode_responses=True,
        socket_timeout=5.0,
        socket_connect_timeout=5.0,
    )


async def store_session(
    client: redis.Redis,
    jti: str,
    user_id: UUID,
    ttl_seconds: int,
) -> None:
    await client.set(f"session:{jti}", str(user_id), ex=ttl_seconds)


async def verify_session(
    client: redis.Redis,
    jti: str,
    user_id: UUID,
) -> bool:
    stored_user_id = await client.get(f"session:{jti}")
    return stored_user_id is not None and stored_user_id == str(user_id)


async def cache_user_profile(
    client: redis.Redis,
    user: dict[str, Any],
    ttl_seconds: int,
) -> None:
    payload = {
        "id": str(user["id"]),
        "email": user["email"],
        "full_name": user["full_name"],
        "is_active": bool(user["is_active"]),
        "created_at": user["created_at"].isoformat()
        if hasattr(user["created_at"], "isoformat")
        else str(user["created_at"]),
    }
    await client.set(f"user:{user['id']}", json.dumps(payload), ex=ttl_seconds)


async def get_cached_user_profile(
    client: redis.Redis,
    user_id: UUID,
) -> dict[str, Any] | None:
    raw = await client.get(f"user:{user_id}")
    if raw is None:
        return None
    return json.loads(raw)
```

=== FILE: app/security.py ===
```python
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import Settings

_password_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
)

# Precomputed valid Argon2id hash used to equalize timing when a user is not found.
_DUMMY_HASH = _password_hasher.hash("dummy-timing-mitigation-value")


def _hash_sync(password: str) -> str:
    return _password_hasher.hash(password)


def _verify_sync(password_hash: str, password: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_hash_sync, password)


async def verify_password(password_hash: str | None, password: str) -> bool:
    target_hash = password_hash if password_hash is not None else _DUMMY_HASH
    verified = await asyncio.to_thread(_verify_sync, target_hash, password)
    return bool(password_hash is not None and verified)


def create_access_token(user_id: UUID, settings: Settings) -> tuple[str, str, int]:
    now = datetime.now(timezone.utc)
    ttl_seconds = settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60
    expires_at = now + timedelta(seconds=ttl_seconds)
    jti = str(uuid4())

    payload: dict[str, Any] = {
        "sub": str(user_id),
        "jti": jti,
        "type": "access",
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }

    token = jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)
    return token, jti, ttl_seconds


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    payload = jwt.decode(
        token,
        settings.JWT_SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("Invalid token type")
    return payload
```

=== FILE: app/schemas.py ===
```python
from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)
    full_name: str = Field(min_length=1, max_length=100)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("full_name")
    @classmethod
    def sanitize_full_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("full_name must not be blank")
        return cleaned


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: UUID
    email: EmailStr
    full_name: str
    is_active: bool
    created_at: datetime
```

=== FILE: app/main.py ===
```python
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID, uuid4

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.db import (
    create_db_pool,
    create_user,
    get_user_by_email,
    get_user_by_id,
    init_schema,
)
from app.redis_client import (
    cache_user_profile,
    create_redis_client,
    get_cached_user_profile,
    store_session,
    verify_session,
)
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from app.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db_pool = await create_db_pool(settings)
    await init_schema(db_pool)
    redis_client = create_redis_client(settings)
    await redis_client.ping()

    app.state.settings = settings
    app.state.db_pool = db_pool
    app.state.redis = redis_client

    try:
        yield
    finally:
        await redis_client.aclose()
        await db_pool.close()


app = FastAPI(
    title="Auth Microservice",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


def get_redis(request: Request):
    return request.app.state.redis


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz(
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[object, Depends(get_redis)],
) -> dict[str, str]:
    try:
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1;")
        await redis_client.ping()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dependency health check failed",
        ) from exc
    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> UserResponse:
    password_hash = await hash_password(payload.password)
    user_id = uuid4()

    try:
        user = await create_user(
            pool=db_pool,
            user_id=user_id,
            email=payload.email,
            full_name=payload.full_name,
            password_hash=password_hash,
        )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already registered",
        ) from exc

    return UserResponse(**user)


@app.post("/login", response_model=TokenResponse, status_code=status.HTTP_200_OK)
async def login(
    payload: LoginRequest,
    settings: Annotated[Settings, Depends(get_app_settings)],
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[object, Depends(get_redis)],
) -> TokenResponse:
    user = await get_user_by_email(db_pool, payload.email)
    stored_hash = user["password_hash"] if user is not None else None

    valid = await verify_password(stored_hash, payload.password)
    if not valid or user is None or not user["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, jti, ttl_seconds = create_access_token(user["id"], settings)
    await store_session(redis_client, jti=jti, user_id=user["id"], ttl_seconds=ttl_seconds)
    await cache_user_profile(
        redis_client,
        user=user,
        ttl_seconds=settings.USER_CACHE_TTL_SECONDS,
    )

    return TokenResponse(access_token=token, expires_in=ttl_seconds)


@app.get("/me", response_model=UserResponse, status_code=status.HTTP_200_OK)
async def get_me(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[object, Depends(get_redis)],
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_access_token(credentials.credentials, settings)
        user_id = UUID(claims["sub"])
        jti = str(claims["jti"])
    except (jwt.PyJWTError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    session_valid = await verify_session(redis_client, jti=jti, user_id=user_id)
    if not session_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    cached_user = await get_cached_user_profile(redis_client, user_id)
    if cached_user is not None:
        if not cached_user.get("is_active", False):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is inactive",
            )
        return UserResponse(**cached_user)

    user = await get_user_by_id(db_pool, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )

    await cache_user_profile(
        redis_client,
        user=user,
        ttl_seconds=settings.USER_CACHE_TTL_SECONDS,
    )
    return UserResponse(**user)
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth-system
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/secret.yaml ===
```yaml
# Do NOT commit real secrets to version control.
# Populate these placeholders at deploy time via sealed-secrets, ExternalSecrets,
# or `kubectl create secret generic auth-secrets ...` in CI/CD.
apiVersion: v1
kind: Secret
metadata:
  name: auth-secrets
  namespace: auth-system
type: Opaque
stringData:
  POSTGRES_USER: "<REPLACE_WITH_POSTGRES_APP_USER>"
  POSTGRES_PASSWORD: "<REPLACE_WITH_STRONG_RANDOM_POSTGRES_PASSWORD>"
  REDIS_PASSWORD: "<REPLACE_WITH_STRONG_RANDOM_REDIS_PASSWORD>"
  JWT_SECRET_KEY: "<REPLACE_WITH_AT_LEAST_32_CHAR_CRYPTO_RANDOM_SECRET>"
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-config
  namespace: auth-system
data:
  POSTGRES_HOST: "auth-postgres"
  POSTGRES_PORT: "5432"
  POSTGRES_DB: "authdb"
  POSTGRES_SSL_MODE: "disable"
  REDIS_HOST: "auth-redis"
  REDIS_PORT: "6379"
  REDIS_SSL: "false"
  JWT_ALGORITHM: "HS256"
  ACCESS_TOKEN_EXPIRE_MINUTES: "30"
  USER_CACHE_TTL_SECONDS: "300"
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-postgres
  namespace: auth-system
  labels:
    app: auth-postgres
spec:
  type: ClusterIP
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
      protocol: TCP
  selector:
    app: auth-postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: auth-postgres
  namespace: auth-system
  labels:
    app: auth-postgres
spec:
  serviceName: auth-postgres
  replicas: 1
  selector:
    matchLabels:
      app: auth-postgres
  template:
    metadata:
      labels:
        app: auth-postgres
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
          image: postgres:16.8-bookworm
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          ports:
            - name: postgres
              containerPort: 5432
              protocol: TCP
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
          resources:
            requests:
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "1Gi"
          readinessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -h 127.0.0.1
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
          livenessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -h 127.0.0.1
            initialDelaySeconds: 30
            periodSeconds: 15
            timeoutSeconds: 5
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
            - name: postgres-run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: postgres-run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
  volumeClaimTemplates:
    - metadata:
        name: postgres-data
      spec:
        accessModes:
          - ReadWriteOnce
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/redis.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: auth-redis
  namespace: auth-system
  labels:
    app: auth-redis
spec:
  type: ClusterIP
  ports:
    - name: redis
      port: 6379
      targetPort: 6379
      protocol: TCP
  selector:
    app: auth-redis
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-redis
  namespace: auth-system
  labels:
    app: auth-redis
spec:
  replicas: 1
  selector:
    matchLabels:
      app: auth-redis
  template:
    metadata:
      labels:
        app: auth-redis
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
          image: redis:7.4.2-bookworm
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          command:
            - /bin/sh
            - -c
            - exec redis-server --requirepass "$REDIS_PASSWORD" --dir /data --appendonly no --save ""
          env:
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: REDIS_PASSWORD
          ports:
            - name: redis
              containerPort: 6379
              protocol: TCP
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          readinessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 ping | grep -q PONG
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
          livenessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli -h 127.0.0.1 ping | grep -q PONG
            initialDelaySeconds: 15
            periodSeconds: 15
            timeoutSeconds: 3
          volumeMounts:
            - name: redis-data
              mountPath: /data
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: redis-data
          emptyDir: {}
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/auth-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: auth-api
  namespace: auth-system
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: auth-api
  namespace: auth-system
  labels:
    app: auth-api
spec:
  type: ClusterIP
  ports:
    - name: http
      port: 8000
      targetPort: 8000
      protocol: TCP
  selector:
    app: auth-api
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: auth-api
  namespace: auth-system
  labels:
    app: auth-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: auth-api
  template:
    metadata:
      labels:
        app: auth-api
    spec:
      serviceAccountName: auth-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-api
          image: auth-microservice:1.0.0
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          envFrom:
            - configMapRef:
                name: auth-config
          env:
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
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: REDIS_PASSWORD
            - name: JWT_SECRET_KEY
              valueFrom:
                secretKeyRef:
                  name: auth-secrets
                  key: JWT_SECRET_KEY
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          readinessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 15
            periodSeconds: 15
            timeoutSeconds: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/networkpolicy.yaml ===
```yaml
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
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-postgres-from-auth-api
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app: auth-postgres
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: auth-api
      ports:
        - protocol: TCP
          port: 5432
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-redis-from-auth-api
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app: auth-redis
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: auth-api
      ports:
        - protocol: TCP
          port: 6379
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-auth-api-traffic
  namespace: auth-system
spec:
  podSelector:
    matchLabels:
      app: auth-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
          podSelector:
            matchLabels:
              app.kubernetes.io/component: controller
      ports:
        - protocol: TCP
          port: 8000
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: auth-postgres
      ports:
        - protocol: TCP
          port: 5432
    - to:
        - podSelector:
            matchLabels:
              app: auth-redis
      ports:
        - protocol: TCP
          port: 6379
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
```