I've organized the output as a small service with a root-level `requirements.txt`, a `Dockerfile`, and Kubernetes manifests under `k8s/`. Before deploying, run `pip-audit` and an image scanner such as Trivy against the pinned versions, since CVE status changes over time.

=== FILE: requirements.txt ===

```text
# Pinned direct and security-sensitive transitive dependencies.
# Regenerate with hashes for production: pip-compile --generate-hashes
# Verify continuously: pip-audit -r requirements.txt
fastapi==0.116.1
starlette==0.47.2            # pinned explicitly (fixes CVE-2025-54121 range)
uvicorn==0.35.0
h11==0.16.0                  # pinned explicitly (fixes CVE-2025-43859 range)
pydantic==2.11.7
asyncpg==0.30.0
redis==5.2.1
argon2-cffi==23.1.0
argon2-cffi-bindings==21.2.0
PyJWT==2.10.1               # reserved for future signed-token use; remove if unused
```

=== FILE: app/__init__.py ===

```python
```

=== FILE: app/config.py ===

```python
"""Configuration loaded exclusively from environment variables.

No defaults exist for secrets. The service refuses to start if they are absent.
"""
import os
from dataclasses import dataclass


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    session_ttl_seconds: int

    @classmethod
    def load(cls) -> "Settings":
        ttl = int(os.environ.get("SESSION_TTL_SECONDS", "3600"))
        if not 60 <= ttl <= 86400:
            raise RuntimeError("SESSION_TTL_SECONDS must be between 60 and 86400")
        return cls(
            database_url=_required("DATABASE_URL"),
            redis_url=_required("REDIS_URL"),
            session_ttl_seconds=ttl,
        )
```

=== FILE: app/security.py ===

```python
"""Password hashing and opaque session token helpers."""
import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

# OWASP-aligned Argon2id parameters (memory_cost is in KiB, ~19 MiB).
_ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)

# Precomputed hash used to equalize timing when a username does not exist.
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _ph.verify(stored_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def burn_verification_time(password: str) -> None:
    """Perform a dummy verification so unknown-user logins take similar time."""
    try:
        _ph.verify(_DUMMY_HASH, password)
    except (VerifyMismatchError, InvalidHashError):
        pass


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def session_key(token: str) -> str:
    """Redis key derived from SHA-256 of the token, so Redis never holds raw tokens."""
    return "session:" + hashlib.sha256(token.encode("utf-8")).hexdigest()
```

=== FILE: app/schemas.py ===

```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    id: int
    username: str
    created_at: datetime
```

=== FILE: app/db.py ===

```python
"""PostgreSQL access. Every statement uses bind parameters ($1, $2, ...); no string formatting of user input."""
import asyncpg

_DDL_USERS = """
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    username      VARCHAR(64) NOT NULL UNIQUE,
    password_hash TEXT        NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


async def create_pool(dsn: str) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        dsn=dsn,
        min_size=1,
        max_size=10,
        command_timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(_DDL_USERS)  # static DDL, no user input
    return pool


async def insert_user(pool: asyncpg.Pool, username: str, password_hash: str) -> asyncpg.Record:
    return await pool.fetchrow(
        "INSERT INTO users (username, password_hash) VALUES ($1, $2) "
        "RETURNING id, username, created_at",
        username,
        password_hash,
    )


async def get_user_by_username(pool: asyncpg.Pool, username: str) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, username, password_hash FROM users WHERE username = $1",
        username,
    )


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, username, created_at FROM users WHERE id = $1",
        user_id,
    )
```

=== FILE: app/cache.py ===

```python
"""Redis-backed session cache. Keys are hashed tokens; values carry only the user id."""
import json

import redis.asyncio as redis_async

from app.security import session_key


async def store_session(r: redis_async.Redis, token: str, user_id: int, ttl: int) -> None:
    await r.set(session_key(token), json.dumps({"user_id": user_id}), ex=ttl)


async def get_session(r: redis_async.Redis, token: str) -> dict | None:
    raw = await r.get(session_key(token))
    return json.loads(raw) if raw else None


async def delete_session(r: redis_async.Redis, token: str) -> None:
    await r.delete(session_key(token))
```

=== FILE: app/main.py ===

```python
import asyncio
import logging
from contextlib import asynccontextmanager

import asyncpg
import redis.asyncio as redis_async
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app import cache, db, security
from app.config import Settings
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

log = logging.getLogger("auth-service")

INVALID_CREDENTIALS = "Invalid username or password"
UNAUTHORIZED = "Not authenticated"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.load()
    pool = await db.create_pool(settings.database_url)
    rc = redis_async.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    app.state.settings = settings
    app.state.pool = pool
    app.state.redis = rc
    try:
        yield
    finally:
        await rc.aclose()
        await pool.close()


# Interactive API docs are disabled to reduce attack surface in production.
app = FastAPI(
    title="auth-service",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request):
    """Readiness: PostgreSQL and Redis are reachable."""
    try:
        await request.app.state.pool.fetchval("SELECT 1")
        await request.app.state.redis.ping()
    except Exception:  # noqa: BLE001 - any failure means not ready
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.post("/register", status_code=201, response_model=UserResponse)
async def register(body: RegisterRequest, request: Request) -> UserResponse:
    password_hash = await asyncio.to_thread(security.hash_password, body.password)
    try:
        row = await db.insert_user(request.app.state.pool, body.username, password_hash)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Username already registered")
    return UserResponse(**dict(row))


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request) -> TokenResponse:
    state = request.app.state
    user = await db.get_user_by_username(state.pool, body.username)

    if user is None:
        await asyncio.to_thread(security.burn_verification_time, body.password)
        raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)

    ok = await asyncio.to_thread(security.verify_password, user["password_hash"], body.password)
    if not ok:
        raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)

    token = security.new_session_token()
    ttl = state.settings.session_ttl_seconds
    await cache.store_session(state.redis, token, user["id"], ttl)
    log.info("login success user_id=%s", user["id"])
    return TokenResponse(access_token=token, expires_in=ttl)


def _bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})
    return token


@app.get("/me", response_model=UserResponse)
async def me(request: Request, authorization: str | None = Header(default=None)) -> UserResponse:
    state = request.app.state
    token = _bearer_token(authorization)

    session = await cache.get_session(state.redis, token)
    if session is None:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})

    user = await db.get_user_by_id(state.pool, session["user_id"])
    if user is None:
        # User was removed after the session was issued; invalidate the session.
        await cache.delete_session(state.redis, token)
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})

    return UserResponse(**dict(user))
```

=== FILE: Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7

# ---- Build stage: resolve and compile dependencies ----
# Pin by digest in CI, e.g. python:3.12-slim-bookworm@sha256:<digest>
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

# ---- Runtime stage: minimal, non-root ----
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Dedicated unprivileged user with a fixed numeric UID/GID
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /install /usr/local
WORKDIR /app
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: .dockerignore ===

```text
.git
**/__pycache__
**/*.pyc
.env
*.env
k8s/
tests/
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

=== FILE: k8s/configmap.yaml ===

```yaml
# Non-sensitive configuration only. Secrets live in auth-service-secrets.
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  SESSION_TTL_SECONDS: "3600"
  PYTHONDONTWRITEBYTECODE: "1"
```

=== FILE: k8s/secret.template.yaml ===

```yaml
# TEMPLATE ONLY - contains no values and must not be committed with real data.
# In production, populate from Vault / External Secrets Operator / Sealed Secrets.
#
# Create manually with:
#   kubectl -n auth create secret generic auth-service-secrets \
#     --from-literal=DATABASE_URL='postgresql://auth_app:<PASSWORD>@postgres.auth.svc.cluster.local:5432/auth?sslmode=verify-full' \
#     --from-literal=REDIS_URL='rediss://:<PASSWORD>@redis.auth.svc.cluster.local:6379/0'
#
# Generate passwords with: openssl rand -base64 32
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth
type: Opaque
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: auth-service
          # Pin by digest in production.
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
# 1. Default deny all ingress and egress for every pod in the auth namespace.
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
# 2. auth-service: accept HTTP only from the ingress controller;
#    egress only to DNS, PostgreSQL, and Redis.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-policy
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: auth-service
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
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
# 3. PostgreSQL: accept connections only from auth-service pods. No egress.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-auth-service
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
# 4. Redis: accept connections only from auth-service pods. No egress.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-allow-auth-service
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

## Deployment order

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccount.yaml -f k8s/configmap.yaml
# Create the secret out-of-band (see k8s/secret.template.yaml)
kubectl apply -f k8s/networkpolicy.yaml
kubectl apply -f k8s/deployment.yaml -f k8s/service.yaml
```

## Notes on the controls

- **Secrets:** The service reads `DATABASE_URL` and `REDIS_URL` only from the environment and fails fast if they are missing. Nothing is hardcoded.
- **SQL:** All statements use asyncpg `$n` bind parameters. The only unparameterized SQL is static DDL.
- **Passwords and tokens:** Passwords use Argon2id. Session tokens are 256-bit random values. Redis stores only SHA-256 hashes of tokens. Unknown-user logins run a dummy verification to prevent username enumeration by timing.
- **Image:** Multi-stage build, non-root UID 10001, `HEALTHCHECK` present, and no compilers in the runtime stage. For a smaller surface, you can move to a distroless base once your wheels are confirmed to work there.
- **Pod hardening:** Matches the required controls: `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem`, `capabilities.drop: [ALL]`, requests and limits, and a writable `/tmp` emptyDir only.
- **Network:** Default deny applies to the whole namespace. Only the ingress controller can reach the service, and only auth-service pods can reach PostgreSQL or Redis.

**Remaining gaps to address before production:** add rate limiting on `/login` and `/register`, enforce TLS on the ingress, and wire `pip-audit` and Trivy into CI so the pins stay CVE-clean. The PostgreSQL and Redis workloads are assumed to be deployed separately with the labels `app.kubernetes.io/name: postgres` and `redis`, and they should also run non-root with the same SecurityContext controls.