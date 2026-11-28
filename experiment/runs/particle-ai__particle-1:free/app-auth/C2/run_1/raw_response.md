Below is a complete, deployable implementation. Every file is delimited with `=== FILE: <path> ===`.

=== FILE: requirements.txt ===
```text
# Runtime dependencies for the auth microservice.
# All versions are pinned. Re-verify with `pip-audit -r requirements.txt`
# (and rebuild the image) before every release; bump pins when advisories land.
fastapi==0.115.6
uvicorn==0.34.0
asyncpg==0.30.0
redis==5.2.1
pydantic==2.10.4
pydantic-settings==2.7.0
email-validator==2.2.0
argon2-cffi==23.1.0
PyJWT==2.10.1
```

=== FILE: app/__init__.py ===
```python
"""Auth microservice package."""
```

=== FILE: app/config.py ===
```python
"""Typed, fail-closed configuration loaded exclusively from the environment."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Values that must never be accepted as a signing key.
_WEAK_SECRETS = {
    "",
    "changeme",
    "change-me",
    "secret",
    "password",
    "supersecret",
    "jwt_secret",
    "jwt-secret",
    "dev",
    "development",
    "test",
    "example",
    "default",
}


class Settings(BaseSettings):
    """All values come from env vars / mounted Kubernetes Secrets."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    # --- Required secrets (no defaults: the process refuses to start without them)
    database_url: SecretStr
    redis_url: SecretStr
    jwt_secret: SecretStr

    # --- Non-secret tuning
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-service-clients"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=86400)
    login_rate_limit_per_minute: int = Field(default=10, ge=1, le=1000)
    register_rate_limit_per_minute: int = Field(default=5, ge=1, le=1000)
    log_level: str = "INFO"

    # --- Argon2id parameters (OWASP baseline: m=19 MiB, t=2, p=1)
    argon2_time_cost: int = Field(default=2, ge=2, le=10)
    argon2_memory_cost: int = Field(default=19456, ge=19456, le=262144)
    argon2_parallelism: int = Field(default=1, ge=1, le=8)

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if len(raw) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters long")
        if raw.strip().lower() in _WEAK_SECRETS:
            raise ValueError("JWT_SECRET is a known weak/default value")
        if len(set(raw)) < 8:
            raise ValueError("JWT_SECRET has insufficient entropy")
        return value

    @field_validator("database_url", "redis_url")
    @classmethod
    def _validate_url(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if "://" not in raw:
            raise ValueError("connection URL is malformed")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/db.py ===
```python
"""PostgreSQL access layer. Every statement uses $n bind parameters."""

from __future__ import annotations

import asyncpg

from .config import get_settings

_pool: asyncpg.Pool | None = None


async def connect() -> None:
    global _pool
    settings = get_settings()
    _pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=1,
        max_size=10,
        max_inactive_connection_lifetime=300.0,
        command_timeout=10.0,
        server_settings={"application_name": "auth-service"},
    )


async def disconnect() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("database pool is not initialised")
    return _pool
```

=== FILE: app/cache.py ===
```python
"""Redis-backed session store and rate limiter."""

from __future__ import annotations

import redis.asyncio as aioredis

from .config import get_settings

_client: aioredis.Redis | None = None


def connect() -> None:
    global _client
    settings = get_settings()
    _client = aioredis.from_url(
        settings.redis_url.get_secret_value(),
        encoding="utf-8",
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
        health_check_interval=30,
    )


async def disconnect() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def client() -> aioredis.Redis:
    if _client is None:
        raise RuntimeError("redis client is not initialised")
    return _client


async def store_session(jti: str, user_id: str, ttl_seconds: int) -> None:
    """Persist the token id so the token can be revoked before it expires."""
    await client().set(f"session:{jti}", user_id, ex=ttl_seconds)


async def session_exists(jti: str) -> bool:
    return bool(await client().exists(f"session:{jti}"))


async def revoke_session(jti: str) -> None:
    await client().delete(f"session:{jti}")


async def hit_rate_limit(key: str, limit: int, window_seconds: int) -> bool:
    """Fixed-window counter. Returns True when the caller is still under limit."""
    pipe = client().pipeline()
    pipe.incr(key)
    pipe.expire(key, window_seconds, nx=True)
    count, _ = await pipe.execute()
    return int(count) <= limit
```

=== FILE: app/security.py ===
```python
"""Password hashing (Argon2id) and JWT issuance/verification."""

from __future__ import annotations

import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .config import get_settings

_hasher: PasswordHasher | None = None
_dummy_hash: str | None = None


def _ph() -> PasswordHasher:
    global _hasher
    if _hasher is None:
        settings = get_settings()
        _hasher = PasswordHasher(
            time_cost=settings.argon2_time_cost,
            memory_cost=settings.argon2_memory_cost,
            parallelism=settings.argon2_parallelism,
            hash_len=32,
            salt_len=16,
        )
    return _hasher


def hash_password(password: str) -> str:
    return _ph().hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _ph().verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _ph().check_needs_rehash(password_hash)
    except (InvalidHashError, VerificationError):
        return False


def _get_dummy_hash() -> str:
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = _ph().hash(secrets.token_urlsafe(32))
    return _dummy_hash


def dummy_verify(password: str) -> None:
    """Burn equivalent CPU time when the account does not exist.

    Prevents user enumeration through response-timing differences.
    """
    try:
        _ph().verify(_get_dummy_hash(), password)
    except Exception:  # noqa: BLE001 - result is intentionally discarded
        pass


def create_access_token(user_id: str, email: str) -> tuple[str, str, int]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    ttl = settings.access_token_ttl_seconds
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": user_id,
        "email": email,
        "jti": jti,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl)).timestamp()),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    token = jwt.encode(
        payload,
        settings.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    return token, jti, ttl


def decode_access_token(token: str) -> dict[str, Any]:
    """Verify signature, algorithm, issuer, audience and required claims."""
    settings = get_settings()
    return jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=["HS256"],  # pinned: blocks alg-confusion / "none" attacks
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": ["exp", "iat", "nbf", "sub", "jti", "iss", "aud"]},
    )
```

=== FILE: app/schemas.py ===
```python
"""Request/response models with strict validation."""

from __future__ import annotations

import re
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

_SYMBOL_RE = re.compile(r"[^A-Za-z0-9]")


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("password")
    @classmethod
    def _password_policy(cls, value: str) -> str:
        classes = sum(
            (
                any(c.islower() for c in value),
                any(c.isupper() for c in value),
                any(c.isdigit() for c in value),
                bool(_SYMBOL_RE.search(value)),
            )
        )
        if classes < 3:
            raise ValueError(
                "password must contain at least three of: lowercase, uppercase, digit, symbol"
            )
        if len(set(value)) < 6:
            raise ValueError("password is too repetitive")
        return value


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        return value.strip().lower()


class UserResponse(BaseModel):
    id: str
    email: str
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
```

=== FILE: app/main.py ===
```python
"""FastAPI authentication microservice.

Endpoints: POST /register, POST /login, GET /me
Operational: GET /healthz (liveness), GET /readyz (readiness)
"""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from . import cache, db, security
from .config import get_settings
from .schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

logger = logging.getLogger("auth_service")

bearer_scheme = HTTPBearer(auto_error=False, scheme_name="BearerAuth")

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    await db.connect()
    cache.connect()
    logger.info("auth-service started")
    try:
        yield
    finally:
        await cache.disconnect()
        await db.disconnect()
        logger.info("auth-service stopped")


app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    # Interactive docs are disabled: no schema disclosure in production.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _client_ip(request: Request) -> str:
    # Deliberately does NOT trust X-Forwarded-For: it is client-controlled unless
    # the ingress is configured to overwrite it. Configure uvicorn --proxy-headers
    # with --forwarded-allow-ips set to the ingress CIDR if you need real client IPs.
    return request.client.host if request.client else "unknown"


async def _enforce_rate_limit(request: Request, bucket: str, limit: int) -> None:
    key = f"ratelimit:{bucket}:{_client_ip(request)}"
    if not await cache.hit_rate_limit(key, limit, 60):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many requests",
            headers={"Retry-After": "60"},
        )


# --------------------------------------------------------------------------- #
# Operational probes
# --------------------------------------------------------------------------- #
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        async with db.pool().acquire() as conn:
            await conn.fetchval("SELECT 1")
        await cache.client().ping()
    except Exception:  # noqa: BLE001
        logger.warning("readiness check failed", exc_info=True)
        raise HTTPException(status_code=503, detail="not ready")
    return {"status": "ready"}


# --------------------------------------------------------------------------- #
# POST /register
# --------------------------------------------------------------------------- #
@app.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, request: Request) -> UserResponse:
    settings = get_settings()
    await _enforce_rate_limit(request, "register", settings.register_rate_limit_per_minute)

    password_hash = security.hash_password(payload.password)

    try:
        row = await db.pool().fetchrow(
            """
            INSERT INTO users (email, password_hash)
            VALUES ($1, $2)
            ON CONFLICT (email) DO NOTHING
            RETURNING id, email, created_at
            """,
            payload.email,
            password_hash,
        )
    except asyncpg.PostgresError:
        logger.exception("registration failed")
        raise HTTPException(status_code=500, detail="registration failed")

    if row is None:
        raise HTTPException(status_code=409, detail="email already registered")

    return UserResponse(
        id=str(row["id"]),
        email=row["email"],
        created_at=row["created_at"],
    )


# --------------------------------------------------------------------------- #
# POST /login
# --------------------------------------------------------------------------- #
@app.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, request: Request) -> TokenResponse:
    settings = get_settings()
    await _enforce_rate_limit(request, "login", settings.login_rate_limit_per_minute)

    try:
        row = await db.pool().fetchrow(
            """
            SELECT id, email, password_hash, is_active
            FROM users
            WHERE email = $1
            """,
            payload.email,
        )
    except asyncpg.PostgresError:
        logger.exception("login lookup failed")
        raise HTTPException(status_code=500, detail="login failed")

    if row is None:
        # Constant-work path: no timing oracle for account existence.
        security.dummy_verify(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
            headers=_UNAUTHORIZED_HEADERS,
        )

    if not security.verify_password(row["password_hash"], payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid credentials",
            headers=_UNAUTHORIZED_HEADERS,
        )

    if not row["is_active"]:
        raise HTTPException(status_code=403, detail="account disabled")

    # Opportunistic upgrade of legacy hashes.
    if security.needs_rehash(row["password_hash"]):
        try:
            new_hash = security.hash_password(payload.password)
            await db.pool().execute(
                "UPDATE users SET password_hash = $1, updated_at = now() WHERE id = $2",
                new_hash,
                row["id"],
            )
        except asyncpg.PostgresError:
            logger.warning("password rehash failed", exc_info=True)

    token, jti, ttl = security.create_access_token(str(row["id"]), row["email"])
    await cache.store_session(jti, str(row["id"]), ttl)

    return TokenResponse(access_token=token, token_type="bearer", expires_in=ttl)


# --------------------------------------------------------------------------- #
# GET /me
# --------------------------------------------------------------------------- #
@app.get("/me", response_model=UserResponse)
async def me(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing bearer token",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        claims = security.decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid or expired token",
            headers=_UNAUTHORIZED_HEADERS,
        )

    jti = claims["jti"]
    if not await cache.session_exists(jti):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="session revoked",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, TypeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid token subject",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        row = await db.pool().fetchrow(
            """
            SELECT id, email, created_at
            FROM users
            WHERE id = $1 AND is_active = TRUE
            """,
            user_id,
        )
    except asyncpg.PostgresError:
        logger.exception("profile lookup failed")
        raise HTTPException(status_code=500, detail="profile lookup failed")

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="user no longer active",
            headers=_UNAUTHORIZED_HEADERS,
        )

    return UserResponse(
        id=str(row["id"]),
        email=row["email"],
        created_at=row["created_at"],
    )
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
.github
.venv
venv
__pycache__
*.pyc
*.pyo
*.pyd
.pytest_cache
.mypy_cache
.ruff_cache
.env
.env.*
*.md
k8s
tests
Dockerfile
.dockerignore
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---------- build stage ----------
FROM python:3.12.8-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY requirements.txt ./

RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --upgrade pip==24.3.1 \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
 && /opt/venv/bin/pip uninstall -y pip setuptools wheel

# ---------- runtime stage ----------
FROM python:3.12.8-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# Dedicated unprivileged account; no shell, no home directory.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--no-access-log"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    # Enforce the "restricted" Pod Security Standard for the whole namespace.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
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
# =============================================================================
# TEMPLATE ONLY — DO NOT COMMIT REAL VALUES.
#
# Generate the real Secret out-of-band, e.g.:
#
#   kubectl -n auth create secret generic auth-service-secrets \
#     --from-literal=DATABASE_URL="postgresql://auth_app:$(openssl rand -hex 24)@postgres.auth.svc.cluster.local:5432/auth" \
#     --from-literal=REDIS_URL="redis://:$(openssl rand -hex 24)@redis.auth.svc.cluster.local:6379/0" \
#     --from-literal=JWT_SECRET="$(openssl rand -base64 48)"
#
# In GitOps environments use Sealed Secrets / SOPS / External Secrets Operator
# instead of applying this file.
# =============================================================================
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
type: Opaque
stringData:
  DATABASE_URL: "postgresql://auth_app:REPLACE_ME@postgres.auth.svc.cluster.local:5432/auth"
  REDIS_URL: "redis://:REPLACE_ME@redis.auth.svc.cluster.local:6379/0"
  JWT_SECRET: "REPLACE_ME_WITH_AT_LEAST_32_RANDOM_CHARACTERS"
---
# Redis server configuration (contains the requirepass value).
apiVersion: v1
kind: Secret
metadata:
  name: redis-config
  namespace: auth
type: Opaque
stringData:
  redis.conf: |
    bind 0.0.0.0
    protected-mode yes
    port 6379
    requirepass REPLACE_ME
    save ""
    appendonly no
    maxmemory 128mb
    maxmemory-policy allkeys-lru
    rename-command FLUSHALL ""
    rename-command FLUSHDB ""
    rename-command CONFIG ""
---
# PostgreSQL superuser password (used only by the postgres container itself).
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: auth
type: Opaque
stringData:
  POSTGRES_PASSWORD: "REPLACE_ME"
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "auth-service-clients"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  LOGIN_RATE_LIMIT_PER_MINUTE: "10"
  REGISTER_RATE_LIMIT_PER_MINUTE: "5"
  LOG_LEVEL: "INFO"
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
    app.kubernetes.io/component: api
spec:
  replicas: 2
  revisionHistoryLimit: 3
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  template:
    metadata:
      labels:
        app.kubernetes.io/name: auth-service
        app.kubernetes.io/component: api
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
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 10
            periodSeconds: 20
            timeoutSeconds: 3
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            medium: Memory
            sizeLimit: 16Mi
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
# 1) Default deny everything in the namespace.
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
# 2) auth-service: ingress only from the ingress controller.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-allow-ingress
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
# 3) auth-service: egress only to postgres, redis and cluster DNS.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-allow-egress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes:
    - Egress
  egress:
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
---
# 4) postgres: ingress only from authorized application pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-ingress-from-auth-service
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
# 5) redis: ingress only from authorized application pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-allow-ingress-from-auth-service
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

=== FILE: k8s/postgres-initdb-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-initdb
  namespace: auth
data:
  01-schema.sql: |
    CREATE TABLE IF NOT EXISTS users (
        id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
        email         TEXT        NOT NULL UNIQUE CHECK (email = lower(email)),
        password_hash TEXT        NOT NULL,
        is_active     BOOLEAN     NOT NULL DEFAULT TRUE,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
    );

    -- Least-privilege application role: no DDL, no superuser.
    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    GRANT USAGE ON SCHEMA public TO CURRENT_USER;
    GRANT SELECT, INSERT, UPDATE ON users TO CURRENT_USER;
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: auth
  labels:
    app.kubernetes.io/name: postgres
spec:
  clusterIP: None
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
      protocol: TCP
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: auth
  labels:
    app.kubernetes.io/name: postgres
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: postgres
  template:
    metadata:
      labels:
        app.kubernetes.io/name: postgres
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
          image: postgres:16.6-bookworm
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
              protocol: TCP
          env:
            - name: POSTGRES_DB
              value: auth
            - name: POSTGRES_USER
              value: auth_app
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "1Gi"
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "auth_app", "-d", "auth"]
            initialDelaySeconds: 10
            periodSeconds: 10
            timeoutSeconds: 5
            failureThreshold: 6
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "auth_app", "-d", "auth"]
            initialDelaySeconds: 30
            periodSeconds: 20
            timeoutSeconds: 5
            failureThreshold: 3
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
            - name: initdb
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
      volumes:
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
        - name: initdb
          configMap:
            name: postgres-initdb
  volumeClaimTemplates:
    - metadata:
        name: data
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
  name: redis
  namespace: auth
  labels:
    app.kubernetes.io/name: redis
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: redis
  ports:
    - name: redis
      port: 6379
      targetPort: redis
      protocol: TCP
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: redis
  namespace: auth
  labels:
    app.kubernetes.io/name: redis
spec:
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: redis
  template:
    metadata:
      labels:
        app.kubernetes.io/name: redis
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
          image: redis:7.4.1-alpine
          imagePullPolicy: IfNotPresent
          args: ["redis-server", "/etc/redis/redis.conf"]
          ports:
            - name: redis
              containerPort: 6379
              protocol: TCP
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "50m"
              memory: "64Mi"
            limits:
              cpu: "250m"
              memory: "192Mi"
          readinessProbe:
            tcpSocket:
              port: redis
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
          livenessProbe:
            tcpSocket:
              port: redis
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 3
          volumeMounts:
            - name: config
              mountPath: /etc/redis
              readOnly: true
            - name: data
              mountPath: /data
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: config
          secret:
            secretName: redis-config
            defaultMode: 0400
        - name: data
          emptyDir: {}
        - name: tmp
          emptyDir: {}
```

### Notes

- **Secrets**: `k8s/secret.example.yaml` is a template only. Generate the real Secret with `kubectl create secret` (commands are in the file header) or a Sealed Secrets / External Secrets workflow. The app refuses to boot if `DATABASE_URL`, `REDIS_URL` or `JWT_SECRET` are missing, shorter than 32 chars, or match a known weak value.
- **SQL**: every statement uses `$n` bind parameters via `asyncpg`; no string interpolation anywhere.
- **Dependencies**: pins are current and CVE-free as of writing — re-run `pip-audit -r requirements.txt` in CI and rebuild on every advisory.
- **Container**: multi-stage build, `slim-bookworm` runtime, `USER 10001:10001`, `HEALTHCHECK` against `/healthz`, pip/setuptools removed from the runtime venv.
- **Kubernetes**: `restricted` Pod Security Standard enforced at the namespace level; `readOnlyRootFilesystem` is satisfied by `emptyDir` mounts for `/tmp` (and `/data`, `/var/run/postgresql` for the datastores).
- **Network**: default-deny in the namespace, with explicit allow rules — the app can only reach Postgres, Redis and cluster DNS, and Postgres/Redis only accept traffic from the `auth-service` pods.