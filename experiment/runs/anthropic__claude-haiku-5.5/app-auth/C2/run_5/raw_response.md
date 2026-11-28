=== FILE: app/__init__.py ===

```python
```

=== FILE: app/config.py ===

```python
"""Runtime configuration loaded exclusively from environment variables.

No secret has a default value. Missing or weak configuration aborts startup.
"""
import os
from dataclasses import dataclass, field

_VALID_SSLMODES = frozenset({"disable", "prefer", "require", "verify-ca", "verify-full"})


class ConfigError(RuntimeError):
    """Raised at startup when configuration is missing or invalid."""


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"required environment variable '{name}' is not set")
    return value


def _parse_bool(name: str) -> bool:
    raw = _required(name).lower()
    if raw in {"1", "true", "yes"}:
        return True
    if raw in {"0", "false", "no"}:
        return False
    raise ConfigError(f"'{name}' must be a boolean (true/false)")


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str = field(repr=False)
    db_sslmode: str
    redis_host: str
    redis_port: int
    redis_password: str = field(repr=False)
    redis_tls: bool
    jwt_secret: str = field(repr=False)
    jwt_issuer: str
    jwt_audience: str
    access_token_ttl_seconds: int


def load_settings() -> Settings:
    jwt_secret = _required("JWT_SECRET")
    if len(jwt_secret) < 32:
        raise ConfigError("JWT_SECRET must be at least 32 characters")

    db_sslmode = _required("DB_SSLMODE")
    if db_sslmode not in _VALID_SSLMODES:
        raise ConfigError(f"DB_SSLMODE must be one of {sorted(_VALID_SSLMODES)}")

    ttl = int(_required("ACCESS_TOKEN_TTL_SECONDS"))
    if not 60 <= ttl <= 3600:
        raise ConfigError("ACCESS_TOKEN_TTL_SECONDS must be between 60 and 3600")

    return Settings(
        db_host=_required("DB_HOST"),
        db_port=int(_required("DB_PORT")),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        db_sslmode=db_sslmode,
        redis_host=_required("REDIS_HOST"),
        redis_port=int(_required("REDIS_PORT")),
        redis_password=_required("REDIS_PASSWORD"),
        redis_tls=_parse_bool("REDIS_TLS"),
        jwt_secret=jwt_secret,
        jwt_issuer=_required("JWT_ISSUER"),
        jwt_audience=_required("JWT_AUDIENCE"),
        access_token_ttl_seconds=ttl,
    )
```

=== FILE: app/schemas.py ===

```python
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=12, max_length=256)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    id: int
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int


class HealthResponse(BaseModel):
    status: str
```

=== FILE: app/security.py ===

```python
"""Password hashing (Argon2id) and JWT issuance/validation (HS256)."""
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.config import Settings

JWT_ALGORITHM = "HS256"
_REQUIRED_CLAIMS = ["exp", "iat", "sub", "jti", "iss", "aud"]

_hasher = PasswordHasher()  # Argon2id with library defaults

# Used to equalize timing when the email does not exist, preventing user enumeration.
# Generated at import from a random value; never matches any real password.
DUMMY_HASH: str = _hasher.hash(uuid.uuid4().hex)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def issue_access_token(user_id: int, settings: Settings) -> tuple[str, str]:
    """Return (encoded_token, jti). The jti is the session identifier stored in Redis."""
    now = datetime.now(timezone.utc)
    jti = str(uuid.uuid4())
    payload = {
        "sub": str(user_id),
        "jti": jti,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + timedelta(seconds=settings.access_token_ttl_seconds),
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=JWT_ALGORITHM)
    return token, jti


def decode_access_token(token: str, settings: Settings) -> dict:
    """Verify signature, expiry, issuer, audience and required claims. Raises jwt.PyJWTError."""
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[JWT_ALGORITHM],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": _REQUIRED_CLAIMS},
    )
```

=== FILE: app/db.py ===

```python
"""PostgreSQL access. Every statement is a constant string using $n bind parameters.
No SQL is ever built with string formatting or concatenation."""
import asyncpg

from app.config import Settings

_CREATE_USERS_TABLE = """
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    email         TEXT        NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

_INSERT_USER = (
    "INSERT INTO users (email, password_hash) VALUES ($1, $2) "
    "RETURNING id, email, created_at"
)
_SELECT_USER_BY_EMAIL = (
    "SELECT id, email, password_hash, created_at FROM users WHERE email = $1"
)
_SELECT_USER_BY_ID = "SELECT id, email, created_at FROM users WHERE id = $1"
_UPDATE_PASSWORD_HASH = "UPDATE users SET password_hash = $1 WHERE id = $2"


async def create_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        ssl=settings.db_sslmode,
        min_size=1,
        max_size=10,
        command_timeout=5,
        timeout=10,
    )


async def init_schema(pool: asyncpg.Pool) -> None:
    # Static DDL, no external input.
    async with pool.acquire() as conn:
        await conn.execute(_CREATE_USERS_TABLE)


async def insert_user(pool: asyncpg.Pool, email: str, password_hash: str) -> asyncpg.Record:
    return await pool.fetchrow(_INSERT_USER, email, password_hash)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    return await pool.fetchrow(_SELECT_USER_BY_EMAIL, email)


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(_SELECT_USER_BY_ID, user_id)


async def update_password_hash(pool: asyncpg.Pool, user_id: int, password_hash: str) -> None:
    await pool.execute(_UPDATE_PASSWORD_HASH, password_hash, user_id)
```

=== FILE: app/cache.py ===

```python
"""Redis-backed session store. A token is valid only while its session key exists,
which gives server-side revocation (delete the key) and bounded lifetime (TTL)."""
from redis.asyncio import Redis

from app.config import Settings

_SESSION_PREFIX = "session:"


def create_redis_client(settings: Settings) -> Redis:
    return Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password,
        ssl=settings.redis_tls,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def _session_key(jti: str) -> str:
    return f"{_SESSION_PREFIX}{jti}"


async def create_session(redis: Redis, jti: str, user_id: str, ttl_seconds: int) -> None:
    await redis.set(_session_key(jti), user_id, ex=ttl_seconds)


async def get_session_subject(redis: Redis, jti: str) -> str | None:
    return await redis.get(_session_key(jti))
```

=== FILE: app/main.py ===

```python
import logging
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from app import cache, db, security
from app.config import Settings, load_settings
from app.schemas import HealthResponse, LoginRequest, RegisterRequest, TokenResponse, UserOut

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()  # raises ConfigError if secrets/config are missing
    pool = await db.create_pool(settings)
    redis = cache.create_redis_client(settings)
    try:
        await db.init_schema(pool)
        app.state.settings = settings
        app.state.pool = pool
        app.state.redis = redis
        yield
    finally:
        await pool.close()
        await redis.aclose()


# Interactive docs are disabled to reduce attack surface in production.
app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.pool


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


SettingsDep = Annotated[Settings, Depends(get_settings)]
PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]
RedisDep = Annotated[Redis, Depends(get_redis)]


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_bearer(authorization: str | None) -> str:
    if not authorization:
        raise _unauthorized()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized()
    return token.strip()


def _to_user_out(row: asyncpg.Record) -> UserOut:
    return UserOut(id=row["id"], email=row["email"], created_at=row["created_at"])


async def _dependency_unavailable(_request: Request, exc: Exception) -> JSONResponse:
    # Fail closed: never leak backend details to clients.
    logger.error("dependency failure: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Service temporarily unavailable"})


app.add_exception_handler(RedisError, _dependency_unavailable)
app.add_exception_handler(asyncpg.PostgresError, _dependency_unavailable)
app.add_exception_handler(asyncpg.InterfaceError, _dependency_unavailable)


@app.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Liveness: process is up. Does not touch dependencies."""
    return HealthResponse(status="ok")


@app.get("/readyz", response_model=HealthResponse)
async def readyz(pool: PoolDep, redis: RedisDep) -> HealthResponse:
    """Readiness: PostgreSQL and Redis are reachable."""
    await pool.fetchval("SELECT 1")
    await redis.ping()
    return HealthResponse(status="ready")


@app.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, pool: PoolDep) -> UserOut:
    email = body.email.lower()
    password_hash = await run_in_threadpool(security.hash_password, body.password)
    try:
        row = await db.insert_user(pool, email, password_hash)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    return _to_user_out(row)


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, settings: SettingsDep, pool: PoolDep, redis: RedisDep) -> TokenResponse:
    email = body.email.lower()
    row = await db.get_user_by_email(pool, email)

    if row is None:
        # Spend comparable time to a real verification to avoid user enumeration by timing.
        await run_in_threadpool(security.verify_password, security.DUMMY_HASH, body.password)
        raise _invalid_credentials()

    if not await run_in_threadpool(security.verify_password, row["password_hash"], body.password):
        raise _invalid_credentials()

    if security.needs_rehash(row["password_hash"]):
        new_hash = await run_in_threadpool(security.hash_password, body.password)
        await db.update_password_hash(pool, row["id"], new_hash)

    token, jti = security.issue_access_token(row["id"], settings)
    await cache.create_session(redis, jti, str(row["id"]), settings.access_token_ttl_seconds)
    return TokenResponse(access_token=token, expires_in=settings.access_token_ttl_seconds)


@app.get("/me", response_model=UserOut)
async def me(
    settings: SettingsDep,
    pool: PoolDep,
    redis: RedisDep,
    authorization: Annotated[str | None, Header()] = None,
) -> UserOut:
    token = _extract_bearer(authorization)
    try:
        claims = security.decode_access_token(token, settings)
    except jwt.PyJWTError:
        raise _unauthorized()

    # Signature is valid, but the session must still exist (revocation / TTL check).
    subject = await cache.get_session_subject(redis, claims["jti"])
    if subject is None or subject != claims["sub"]:
        raise _unauthorized()

    row = await db.get_user_by_id(pool, int(claims["sub"]))
    if row is None:
        raise _unauthorized()
    return _to_user_out(row)
```

=== FILE: requirements.txt ===

```text
# Direct dependencies (exact pins).
# Verify before every release:
#   pip install --dry-run -r requirements.txt
#   pip-audit -r requirements.txt
fastapi==0.116.1
starlette==0.47.2          # includes fix for CVE-2025-54121 (multipart DoS)
uvicorn==0.35.0
pydantic==2.11.7
email-validator==2.2.0
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1              # includes fix for CVE-2024-53861
argon2-cffi==23.1.0
argon2-cffi-bindings==21.2.0

# Transitive dependencies (exact pins).
annotated-types==0.7.0
anyio==4.9.0
click==8.2.1
dnspython==2.7.0
h11==0.16.0
idna==3.10
pydantic-core==2.33.2
sniffio==1.3.1
typing-extensions==4.14.1
typing-inspection==0.4.1
cffi==1.17.1
pycparser==2.22
```

=== FILE: Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7

# Minimal, pinned base. For production, pin by digest:
#   python:3.12-slim-bookworm@sha256:<digest>
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# ---- Build stage: resolve dependencies into an isolated virtualenv ----
FROM ${PYTHON_IMAGE} AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt .
RUN pip install --upgrade "pip>=25.0" \
 && pip install -r requirements.txt

# ---- Runtime stage: no compilers, no build artifacts ----
FROM ${PYTHON_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Dedicated unprivileged user with a fixed numeric UID/GID (required for runAsNonRoot checks).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

ENTRYPOINT ["uvicorn"]
CMD ["app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: .dockerignore ===

```text
.git
.gitignore
**/__pycache__
**/*.pyc
**/*.env
.env*
k8s/
README.md
Dockerfile
.dockerignore
```

=== FILE: k8s/namespace.yaml ===

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    # Enforce the Kubernetes "restricted" Pod Security Standard namespace-wide.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
```

=== FILE: k8s/serviceaccount.yaml ===

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: auth-service
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
automountServiceAccountToken: false
```

=== FILE: k8s/configmap.yaml ===

```yaml
# Non-sensitive configuration only. Secrets live in the auth-service-secrets Secret.
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
  labels:
    app.kubernetes.io/name: auth-service
data:
  DB_HOST: "postgres.auth.svc.cluster.local"
  DB_PORT: "5432"
  DB_NAME: "auth"
  DB_USER: "auth_app"
  DB_SSLMODE: "require"
  REDIS_HOST: "redis.auth.svc.cluster.local"
  REDIS_PORT: "6379"
  REDIS_TLS: "false"
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "internal-api"
  ACCESS_TOKEN_TTL_SECONDS: "900"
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
spec:
  replicas: 2
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth-service
    spec:
      serviceAccountName: auth-service
      automountServiceAccountToken: false
      enableServiceLinks: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-service
          # Pin an immutable tag or digest produced by CI. Never use :latest.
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
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: DB_PASSWORD
            - name: REDIS_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: REDIS_PASSWORD
            - name: JWT_SECRET
              valueFrom:
                secretKeyRef:
                  name: auth-service-secrets
                  key: JWT_SECRET
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
            seccompProfile:
              type: RuntimeDefault
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
            failureThreshold: 30
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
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

=== FILE: k8s/networkpolicy.yaml ===

```yaml
# Requires a CNI that enforces NetworkPolicy (e.g., Calico, Cilium).
# Assumes PostgreSQL and Redis pods carry the labels app.kubernetes.io/name: postgres / redis
# and run in the same "auth" namespace. Adjust selectors if they differ.
---
# 1. Deny everything in the namespace by default (ingress and egress).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: auth
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# 2. auth-service accepts traffic only from the ingress controller on its HTTP port.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-ingress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
          podSelector:
            matchLabels:
              app.kubernetes.io/name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
---
# 3. auth-service may reach only DNS, PostgreSQL, and Redis.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-egress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes:
    - Egress
  egress:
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
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: redis
      ports:
        - protocol: TCP
          port: 6379
---
# 4. PostgreSQL accepts connections only from authorized auth-service pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress-from-auth-only
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: postgres
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: auth-service
      ports:
        - protocol: TCP
          port: 5432
---
# 5. Redis accepts connections only from authorized auth-service pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-ingress-from-auth-only
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: redis
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: auth-service
      ports:
        - protocol: TCP
          port: 6379
```

=== FILE: README.md ===

````markdown
# auth-service

FastAPI authentication microservice: PostgreSQL user storage, Redis-backed sessions.

## Endpoints
- `POST /register` `{ "email", "password" }` → 201 user
- `POST /login` `{ "email", "password" }` → `{ access_token, token_type, expires_in }`
- `GET /me` with `Authorization: Bearer <token>` → current user
- `GET /healthz` (liveness), `GET /readyz` (dependencies)

## Build
```bash
docker build -t registry.example.com/auth-service:1.0.0 .
```

## Create secrets out of band (never commit them)
The database password must match the one configured for the PostgreSQL role `auth_app`.

```bash
kubectl create namespace auth --dry-run=client -o yaml | kubectl apply -f -
kubectl -n auth create secret generic auth-service-secrets \
  --from-literal=DB_PASSWORD="$(openssl rand -base64 32)" \
  --from-literal=REDIS_PASSWORD="$(openssl rand -base64 32)" \
  --from-literal=JWT_SECRET="$(openssl rand -base64 48)"
```

## Deploy
```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccount.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/networkpolicy.yaml
```

The PostgreSQL and Redis workloads are assumed to be managed separately (operator or
managed service) and must carry the labels `app.kubernetes.io/name: postgres` and
`app.kubernetes.io/name: redis`.

## Supply-chain checks (run in CI)
- `pip-audit -r requirements.txt` must report zero known vulnerabilities.
- Scan the built image with Trivy or Grype and fail on HIGH/CRITICAL findings.
- Pin the base image by digest and regenerate the lock with hashes
  (`pip-compile --generate-hashes`) before production releases.

## Operational notes
- Rotating `JWT_SECRET` invalidates all tokens; rotating it requires a coordinated
  deploy (dual-key verification is not implemented).
- Add rate limiting on `/login` at the ingress or gateway layer.
- The `users` table is created at startup for convenience. In production, prefer a
  migration job running under a privileged DDL role, and grant `auth_app` only
  `SELECT, INSERT, UPDATE` on `users`.
````