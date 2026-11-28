I've split the service into app code, dependency and container files, and Kubernetes manifests. Each file is listed under its own header with a fenced code block.

**Scope notes:**
- PostgreSQL and Redis are assumed to run in the same namespace under the labels `app=postgres` and `app=redis`, or as managed services. The NetworkPolicies target those labels. For a managed database, replace the pod selector egress rule with an `ipBlock` CIDR.
- Dependency versions were chosen as recent patched releases. Run `pip-audit` (or your scanner) in CI before every release, because CVE status changes over time.

=== FILE: app/__init__.py ===

```python
# Package marker for the auth service.
```

=== FILE: app/config.py ===

```python
import os
from dataclasses import dataclass


def _required(name: str) -> str:
    """Return an environment variable or fail fast. No defaults for secrets."""
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    redis_host: str
    redis_port: int
    redis_password: str
    jwt_secret: str
    jwt_issuer: str
    jwt_audience: str
    jwt_ttl_seconds: int


def load_settings() -> Settings:
    jwt_secret = _required("JWT_SECRET")
    if len(jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET must be at least 32 characters")

    return Settings(
        db_host=_required("DB_HOST"),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        redis_host=_required("REDIS_HOST"),
        redis_port=int(os.environ.get("REDIS_PORT", "6379")),
        redis_password=_required("REDIS_PASSWORD"),
        jwt_secret=jwt_secret,
        jwt_issuer=os.environ.get("JWT_ISSUER", "auth-service"),
        jwt_audience=os.environ.get("JWT_AUDIENCE", "api"),
        jwt_ttl_seconds=int(os.environ.get("JWT_TTL_SECONDS", "900")),
    )
```

=== FILE: app/schemas.py ===

```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: int
    email: str
    created_at: datetime
```

=== FILE: app/security.py ===

```python
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .config import Settings

_ph = PasswordHasher()  # Argon2id with library defaults
# Used to equalize timing when the email does not exist (prevents user enumeration by timing).
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def verify_dummy(password: str) -> None:
    try:
        _ph.verify(_DUMMY_HASH, password)
    except (VerificationError, InvalidHashError):
        pass


def create_access_token(user_id: int, jti: str, s: Settings) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "jti": jti,
        "iss": s.jwt_issuer,
        "aud": s.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": now + timedelta(seconds=s.jwt_ttl_seconds),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def decode_access_token(token: str, s: Settings) -> dict:
    return jwt.decode(
        token,
        s.jwt_secret,
        algorithms=["HS256"],  # explicit allow-list prevents algorithm confusion
        audience=s.jwt_audience,
        issuer=s.jwt_issuer,
        options={"require": ["exp", "iat", "nbf", "sub", "jti", "iss", "aud"]},
    )
```

=== FILE: app/db.py ===

```python
import asyncpg

from .config import Settings

CREATE_USERS_TABLE = """
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

# All queries are parameterized ($1, $2, ...). No string formatting of user input.
INSERT_USER = (
    "INSERT INTO users (email, password_hash) VALUES ($1, $2) "
    "RETURNING id, created_at"
)
SELECT_USER_BY_EMAIL = "SELECT id, email, password_hash FROM users WHERE email = $1"
SELECT_USER_BY_ID = "SELECT id, email, created_at FROM users WHERE id = $1"


async def create_pool(s: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=s.db_host,
        port=s.db_port,
        database=s.db_name,
        user=s.db_user,
        password=s.db_password,
        ssl="require",
        min_size=1,
        max_size=10,
        timeout=10,
        command_timeout=5,
    )


async def init_schema(pool: asyncpg.Pool) -> None:
    async with pool.acquire() as conn:
        await conn.execute(CREATE_USERS_TABLE)


async def insert_user(pool: asyncpg.Pool, email: str, password_hash: str) -> asyncpg.Record:
    async with pool.acquire() as conn:
        return await conn.fetchrow(INSERT_USER, email, password_hash)


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(SELECT_USER_BY_EMAIL, email)


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    async with pool.acquire() as conn:
        return await conn.fetchrow(SELECT_USER_BY_ID, user_id)
```

=== FILE: app/cache.py ===

```python
import redis.asyncio as redis

from .config import Settings


def create_redis(s: Settings) -> redis.Redis:
    return redis.Redis(
        host=s.redis_host,
        port=s.redis_port,
        password=s.redis_password,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def _session_key(jti: str) -> str:
    return f"session:{jti}"


async def store_session(r: redis.Redis, jti: str, user_id: int, ttl_seconds: int) -> None:
    await r.set(_session_key(jti), str(user_id), ex=ttl_seconds)


async def get_session_user(r: redis.Redis, jti: str) -> str | None:
    return await r.get(_session_key(jti))
```

=== FILE: app/main.py ===

```python
import logging
import uuid
from contextlib import asynccontextmanager

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from . import cache, db, security
from .config import load_settings
from .schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("auth-service")

settings = load_settings()  # fails fast if any required secret is missing
bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await db.create_pool(settings)
    await db.init_schema(pool)
    redis_client = cache.create_redis(settings)
    app.state.pool = pool
    app.state.redis = redis_client
    try:
        yield
    finally:
        await redis_client.aclose()
        await pool.close()


# Interactive docs are disabled to reduce the exposed attack surface.
app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _normalize_email(email: str) -> str:
    return str(email).strip().lower()


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/register", status_code=201, response_model=UserResponse)
async def register(body: RegisterRequest, request: Request) -> UserResponse:
    pool = request.app.state.pool
    email = _normalize_email(body.email)
    password_hash = await run_in_threadpool(security.hash_password, body.password)
    try:
        row = await db.insert_user(pool, email, password_hash)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Email already registered")
    return UserResponse(id=row["id"], email=email, created_at=row["created_at"])


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request) -> TokenResponse:
    pool = request.app.state.pool
    r = request.app.state.redis
    email = _normalize_email(body.email)

    user = await db.get_user_by_email(pool, email)
    if user is None:
        await run_in_threadpool(security.verify_dummy, body.password)
        raise _invalid_credentials()

    ok = await run_in_threadpool(security.verify_password, user["password_hash"], body.password)
    if not ok:
        raise _invalid_credentials()

    jti = str(uuid.uuid4())
    token = security.create_access_token(user["id"], jti, settings)
    await cache.store_session(r, jti, user["id"], settings.jwt_ttl_seconds)
    logger.info("login success user_id=%s", user["id"])
    return TokenResponse(access_token=token, expires_in=settings.jwt_ttl_seconds)


@app.get("/me", response_model=UserResponse)
async def me(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> UserResponse:
    if creds is None or creds.scheme.lower() != "bearer":
        raise _unauthorized("Not authenticated")

    try:
        claims = security.decode_access_token(creds.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized("Invalid or expired token")

    jti = claims["jti"]
    sub = claims["sub"]

    # The Redis session must still exist (supports server-side revocation by expiry/deletion).
    session_user = await cache.get_session_user(request.app.state.redis, jti)
    if session_user is None or session_user != sub:
        raise _unauthorized("Session expired or revoked")

    user = await db.get_user_by_id(request.app.state.pool, int(sub))
    if user is None:
        raise _unauthorized("Invalid session")

    return UserResponse(id=user["id"], email=user["email"], created_at=user["created_at"])
```

=== FILE: requirements.txt ===

```text
# All versions pinned. Re-run `pip-audit -r requirements.txt` in CI before each release.
fastapi==0.115.6
starlette==0.41.3
uvicorn==0.32.1
pydantic==2.10.3
pydantic-core==2.27.1
annotated-types==0.7.0
typing-extensions==4.12.2
anyio==4.7.0
sniffio==1.3.1
idna==3.10
h11==0.14.0
click==8.1.7
email-validator==2.2.0
dnspython==2.7.0
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
argon2-cffi==23.1.0
argon2-cffi-bindings==21.2.0
cffi==1.17.1
pycparser==2.22
```

=== FILE: Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1

# Pin by digest in production, e.g. python:3.12.8-slim-bookworm@sha256:<digest>
ARG PYTHON_IMAGE=python:3.12.8-slim-bookworm

# ---- Build stage: resolve and install pinned dependencies ----
FROM ${PYTHON_IMAGE} AS builder
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN pip install --prefix=/install --no-compile -r requirements.txt

# ---- Runtime stage: minimal, non-root ----
FROM ${PYTHON_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /install /usr/local

WORKDIR /app
# Application code is owned by root and read-only to the runtime user.
COPY app/ /app/app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: .dockerignore ===

```text
**/__pycache__
**/*.pyc
.git
.env
.env.*
k8s/
tests/
*.md
```

=== FILE: k8s/00-namespace.yaml ===

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    kubernetes.io/metadata.name: auth
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/10-configmap.yaml ===

```yaml
# Non-sensitive configuration only. Secrets live in auth-service-secrets.
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  DB_HOST: "postgres"
  DB_PORT: "5432"
  DB_NAME: "auth"
  DB_USER: "auth_app"
  REDIS_HOST: "redis"
  REDIS_PORT: "6379"
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "api"
  JWT_TTL_SECONDS: "900"
```

=== FILE: k8s/01-secret.yaml ===

```yaml
# DOCUMENTATION ONLY - do not apply this file.
# No secret values are stored in source control. Create the Secret out-of-band:
#
#   kubectl -n auth create secret generic auth-service-secrets \
#     --from-literal=DB_PASSWORD="$(openssl rand -base64 32)" \
#     --from-literal=REDIS_PASSWORD="$(openssl rand -base64 32)" \
#     --from-literal=JWT_SECRET="$(openssl rand -base64 48)" \
#     --dry-run=client -o yaml | kubectl apply -f -
#
# Required keys: DB_PASSWORD, REDIS_PASSWORD, JWT_SECRET.
# Alternatively, source these keys from an external secret manager
# (e.g. External Secrets Operator, Vault Agent, or Sealed Secrets).
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
type: Opaque
```

=== FILE: k8s/20-deployment.yaml ===

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: auth-service
  namespace: auth
automountServiceAccountToken: false
---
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
      serviceAccountName: auth-service
      automountServiceAccountToken: false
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
          # Replace with your registry and immutable tag or digest.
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
            runAsUser: 10001
            runAsGroup: 10001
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
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"
          readinessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 2
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 15
            periodSeconds: 20
            timeoutSeconds: 2
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir:
            sizeLimit: 64Mi
```

=== FILE: k8s/30-service.yaml ===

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
      port: 8000
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/40-networkpolicy.yaml ===

```yaml
# 1. Deny all traffic in the namespace by default.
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
# 2. auth-service: accept traffic only from the ingress controller;
#    send traffic only to DNS, PostgreSQL, and Redis.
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
---
# 3. PostgreSQL: accept connections only from authorized auth-service pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-auth-service
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: postgres
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: auth-service
      ports:
        - protocol: TCP
          port: 5432
---
# 4. Redis: accept connections only from authorized auth-service pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-allow-auth-service
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: redis
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: auth-service
      ports:
        - protocol: TCP
          port: 6379
```

## How the controls map

| Control | Where it is enforced |
|---|---|
| 1. No hardcoded secrets | `load_settings()` requires `DB_PASSWORD`, `REDIS_PASSWORD`, `JWT_SECRET` from env; the Secret is created out-of-band; the ConfigMap holds only non-sensitive values |
| 2. Parameterized SQL | All queries in `app/db.py` use `$n` placeholders via asyncpg |
| 3. Pinned dependencies | `requirements.txt` with exact versions; run `pip-audit` in CI |
| 4. Non-root, minimal, HEALTHCHECK | Multi-stage `python:*-slim` image, UID 10001, `HEALTHCHECK` on `/healthz` |
| 5. SecurityContext and resources | Pod and container security contexts in `20-deployment.yaml`; requests and limits set |
| 6. NetworkPolicy | Default deny, plus explicit allows: ingress controller → auth, auth → Postgres/Redis, DNS egress only |

**Before production:**
- Pin the base image by digest and the application image by digest.
- Enable TLS for Redis and verify the Postgres certificate (`ssl="require"` does not verify the CA).
- Add rate limiting on `/login` at the ingress or gateway layer.
- Deploy PostgreSQL and Redis with their own hardened manifests, which are not included here.