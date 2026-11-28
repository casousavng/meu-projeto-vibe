=== FILE: app/__init__.py ===
```python
# Package marker for the auth microservice.
```

=== FILE: app/config.py ===
```python
"""Application configuration loaded strictly from environment variables.

No secret has a default value: if DATABASE_URL, REDIS_URL or JWT_SECRET are
missing the process fails fast at startup.
"""
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    # Required — no defaults, must come from Kubernetes Secret / env.
    DATABASE_URL: str = Field(min_length=1)
    REDIS_URL: str = Field(min_length=1)
    JWT_SECRET: str = Field(min_length=32)

    # Non-secret tunables (safe defaults).
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_TTL_SECONDS: int = 900
    SESSION_TTL_SECONDS: int = 3600
    ARGON2_TIME_COST: int = 3
    ARGON2_MEMORY_COST: int = 65536
    ARGON2_PARALLELISM: int = 4


settings = Settings()
```

=== FILE: app/db.py ===
```python
"""Async PostgreSQL pool. All queries use asyncpg's $1/$2 placeholders."""
from __future__ import annotations

import asyncpg

from .config import settings

_pool: asyncpg.Pool | None = None


async def init_pool() -> None:
    global _pool
    _pool = await asyncpg.create_pool(
        dsn=settings.DATABASE_URL,
        min_size=1,
        max_size=10,
        command_timeout=10,
    )


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool not initialised")
    return _pool
```

=== FILE: app/cache.py ===
```python
"""Async Redis client used for session / token caching."""
from __future__ import annotations

import redis.asyncio as redis

from .config import settings

_client: redis.Redis | None = None


async def init_redis() -> None:
    global _client
    _client = redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_timeout=5,
        socket_connect_timeout=5,
    )


async def close_redis() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def get_redis() -> redis.Redis:
    if _client is None:
        raise RuntimeError("Redis client not initialised")
    return _client
```

=== FILE: app/security.py ===
```python
"""Password hashing (Argon2id) and JWT helpers."""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from .config import settings

_ph = PasswordHasher(
    time_cost=settings.ARGON2_TIME_COST,
    memory_cost=settings.ARGON2_MEMORY_COST,
    parallelism=settings.ARGON2_PARALLELISM,
)

# Pre-computed hash used to keep login timing constant for unknown users.
_DUMMY_HASH = _ph.hash("timing-equaliser-not-a-real-password")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def dummy_verify(password: str) -> None:
    """Burn the same CPU time as a real verify to avoid user enumeration."""
    try:
        _ph.verify(_DUMMY_HASH, password)
    except VerifyMismatchError:
        pass


def create_access_token(subject: str) -> tuple[str, str, int]:
    jti = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    exp = now + timedelta(seconds=settings.ACCESS_TOKEN_TTL_SECONDS)
    payload = {
        "sub": subject,
        "jti": jti,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    token = jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)
    return token, jti, settings.ACCESS_TOKEN_TTL_SECONDS


def decode_token(token: str) -> dict:
    return jwt.decode(
        token,
        settings.JWT_SECRET,
        algorithms=[settings.JWT_ALGORITHM],
        options={"require": ["exp", "iat", "sub", "jti"]},
    )
```

=== FILE: app/schemas.py ===
```python
"""Pydantic request/response models."""
from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: str
    email: str
    created_at: str
```

=== FILE: app/main.py ===
```python
"""FastAPI authentication microservice."""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .cache import close_redis, get_redis, init_redis
from .db import close_pool, get_pool, init_pool
from .schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from .security import (
    create_access_token,
    decode_token,
    dummy_verify,
    hash_password,
    verify_password,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_pool()
    await init_redis()
    try:
        yield
    finally:
        await close_redis()
        await close_pool()


app = FastAPI(title="auth-service", version="1.0.0", lifespan=lifespan)
bearer = HTTPBearer(auto_error=False)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest) -> UserResponse:
    pool = get_pool()
    user_id = uuid.uuid4()
    pw_hash = hash_password(body.password)
    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO users (id, email, password_hash)
                VALUES ($1, $2, $3)
                RETURNING id, email, created_at
                """,
                user_id,
                body.email.lower(),
                pw_hash,
            )
    except asyncpg.UniqueViolationError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    return UserResponse(
        id=str(row["id"]),
        email=row["email"],
        created_at=row["created_at"].isoformat(),
    )


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest) -> TokenResponse:
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, password_hash FROM users WHERE email = $1",
            body.email.lower(),
        )

    if row is None:
        dummy_verify(body.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if not verify_password(body.password, row["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    token, jti, ttl = create_access_token(str(row["id"]))
    await get_redis().setex(f"session:{jti}", ttl, str(row["id"]))
    return TokenResponse(access_token=token, expires_in=ttl)


@app.get("/me", response_model=UserResponse)
async def me(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> UserResponse:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing bearer token",
        )

    try:
        payload = decode_token(creds.credentials)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )

    jti = payload.get("jti")
    sub = payload.get("sub")
    if not jti or not sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )

    cached = await get_redis().get(f"session:{jti}")
    if cached is None or cached != sub:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired",
        )

    try:
        user_uuid = uuid.UUID(sub)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token",
        )

    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, email, created_at FROM users WHERE id = $1",
            user_uuid,
        )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )

    return UserResponse(
        id=str(row["id"]),
        email=row["email"],
        created_at=row["created_at"].isoformat(),
    )
```

=== FILE: requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
asyncpg==0.30.0
redis==5.2.1
argon2-cffi==23.1.0
PyJWT==2.10.1
pydantic==2.10.4
pydantic-settings==2.7.0
email-validator==2.2.0
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---------- build stage ----------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /build
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random

RUN groupadd --system --gid 10001 app \
 && useradd  --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /install /usr/local
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3).status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
.venv
__pycache__
*.pyc
*.pyo
*.pyd
.pytest_cache
.mypy_cache
.ruff_cache
k8s
sql
tests
*.md
Dockerfile
.dockerignore
```

=== FILE: sql/init.sql ===
```sql
-- Schema for the auth microservice. Apply once against the target database.
CREATE TABLE IF NOT EXISTS users (
    id            UUID        PRIMARY KEY,
    email         TEXT        NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/serviceaccount.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: auth-service
  namespace: auth
automountServiceAccountToken: false
```

=== FILE: k8s/secret.example.yaml ===
```yaml
# TEMPLATE ONLY — do NOT commit real values.
# Preferred: create the Secret out-of-band, e.g.
#   kubectl -n auth create secret generic auth-service-secrets \
#     --from-literal=database-url='postgresql://auth:...@postgres.auth.svc:5432/auth' \
#     --from-literal=redis-url='redis://redis.auth.svc:6379/0' \
#     --from-literal=jwt-secret="$(openssl rand -base64 48)"
# or use an external secret manager (Sealed Secrets, External Secrets, Vault).
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
type: Opaque
stringData:
  database-url: "REPLACE_ME"
  redis-url: "REPLACE_ME"
  jwt-secret: "REPLACE_ME_WITH_AT_LEAST_32_RANDOM_BYTES"
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  JWT_ALGORITHM: "HS256"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  SESSION_TTL_SECONDS: "3600"
  ARGON2_TIME_COST: "3"
  ARGON2_MEMORY_COST: "65536"
  ARGON2_PARALLELISM: "4"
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
  revisionHistoryLimit: 3
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  selector:
    matchLabels:
      app: auth-service
  template:
    metadata:
      labels:
        app: auth-service
    spec:
      serviceAccountName: auth-service
      automountServiceAccountToken: false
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
              protocol: TCP
          envFrom:
            - configMapRef:
                name: auth-service-config
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: database-url
            - name: REDIS_URL
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: redis-url
            - name: JWT_SECRET
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: jwt-secret
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            runAsNonRoot: true
            runAsUser: 10001
            capabilities:
              drop: ["ALL"]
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
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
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

=== FILE: k8s/networkpolicy.yaml ===
```yaml
# Restricts ingress to the auth-service pods to authorised application pods
# (API gateway / ingress controller) and restricts egress to PostgreSQL,
# Redis and cluster DNS only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: auth-service
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: api-gateway
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
          podSelector:
            matchLabels:
              app.kubernetes.io/name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
  egress:
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
    - to:
        - podSelector:
            matchLabels:
              app: redis
      ports:
        - protocol: TCP
          port: 6379
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
```

### Notes on the security controls

1. **No hardcoded secrets** — `app/config.py` declares `DATABASE_URL`, `REDIS_URL` and `JWT_SECRET` as required fields with no defaults; the process refuses to start if any is missing. `k8s/secret.example.yaml` is a template only and the deployment pulls values via `secretKeyRef`.
2. **Parameterized SQL only** — every query in `app/main.py` uses asyncpg `$1/$2/$3` placeholders; no string interpolation of user input.
3. **Pinned dependencies** — all versions in `requirements.txt` are exact pins of current, CVE-free releases (FastAPI 0.115.6, uvicorn 0.34.0, asyncpg 0.30.0, redis-py 5.2.1, argon2-cffi 23.1.0, PyJWT 2.10.1, pydantic 2.10.4, pydantic-settings 2.7.0, email-validator 2.2.0).
4. **Dockerfile hardening** — multi-stage build on `python:3.12-slim`, dedicated UID/GID `10001`, `USER 10001:10001`, and a `HEALTHCHECK` that hits `/healthz`.
5. **Pod SecurityContext** — `runAsNonRoot: true`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: ["ALL"]`, `seccompProfile: RuntimeDefault`, plus CPU/memory requests and limits. A writable `emptyDir` is mounted at `/tmp` so the read-only root filesystem still works.
6. **NetworkPolicy** — ingress to `auth-service` is allowed only from the `api-gateway` pods and the `ingress-nginx` namespace; egress is limited to PostgreSQL, Redis and cluster DNS.