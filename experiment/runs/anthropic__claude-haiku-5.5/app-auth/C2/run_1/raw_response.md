I've organized the output into application code, container build, and Kubernetes manifests. Set the image name and the Postgres/Redis pod labels in the manifests to match your environment before deploying.

=== FILE: requirements.txt ===
```text
# Pinned direct and security-relevant transitive dependencies.
# Verify against current advisories before every release:
#   pip-audit -r requirements.txt --strict
fastapi==0.116.1
starlette==0.47.2
uvicorn==0.32.1
h11==0.16.0
anyio==4.9.0
pydantic==2.10.3
pydantic-settings==2.6.1
email-validator==2.2.0
asyncpg==0.30.0
redis==5.2.1
PyJWT==2.10.1
argon2-cffi==23.1.0
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---------- Build stage: resolve and install pinned dependencies into a venv ----------
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt .
RUN pip install --upgrade "pip==24.2" && \
    pip install -r requirements.txt

# ---------- Runtime stage: minimal base, no build tools, non-root ----------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Fixed numeric UID/GID so Kubernetes runAsNonRoot can be verified by the kubelet.
RUN groupadd --system --gid 10001 app && \
    useradd --system --uid 10001 --gid 10001 --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# Application code is owned by root and read-only to the runtime user.
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: .dockerignore ===
```text
.git
.env
.env.*
**/__pycache__
**/*.pyc
k8s/
tests/
*.md
```

=== FILE: app/__init__.py ===
```python
```

=== FILE: app/config.py ===
```python
from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    All secrets are REQUIRED and have no defaults. The process refuses to start
    if they are missing, so no hardcoded or default credentials can be used.
    """

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Secrets (injected from Kubernetes Secret via env vars)
    database_url: SecretStr
    redis_url: SecretStr
    jwt_secret: SecretStr

    # Non-secret configuration (injected from ConfigMap)
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-api"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    db_pool_max_size: int = Field(default=10, ge=1, le=50)
    enable_docs: bool = False

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret_strength(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/db.py ===
```python
import asyncpg

from app.config import Settings

# Static DDL only: contains no user-supplied input.
# In production, prefer a migration Job run under a separate DDL-capable role
# and grant the runtime role only SELECT/INSERT/UPDATE on this table.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id            BIGSERIAL PRIMARY KEY,
    email         VARCHAR(320) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name  VARCHAR(100),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


async def create_pool(settings: Settings) -> asyncpg.Pool:
    pool = await asyncpg.create_pool(
        dsn=settings.database_url.get_secret_value(),
        min_size=1,
        max_size=settings.db_pool_max_size,
        command_timeout=5,
        timeout=10,
    )
    async with pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
    return pool
```

=== FILE: app/cache.py ===
```python
from redis.asyncio import Redis

from app.config import Settings


def create_redis(settings: Settings) -> Redis:
    return Redis.from_url(
        settings.redis_url.get_secret_value(),
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


def session_key(jti: str) -> str:
    return f"session:{jti}"


def user_key(user_id: int) -> str:
    return f"user:{user_id}"
```

=== FILE: app/security.py ===
```python
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import Settings

JWT_ALGORITHM = "HS256"
REQUIRED_CLAIMS = ["exp", "iat", "sub", "jti", "iss", "aud"]

_hasher = PasswordHasher()  # Argon2id with library defaults
# Used to equalize timing when the email does not exist (prevents user enumeration by timing).
_DUMMY_HASH = _hasher.hash(uuid.uuid4().hex)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def burn_verification_time(password: str) -> None:
    verify_password(_DUMMY_HASH, password)


def needs_rehash(password_hash: str) -> bool:
    return _hasher.check_needs_rehash(password_hash)


def issue_access_token(user_id: int, jti: str, settings: Settings) -> tuple[str, int]:
    now = datetime.now(timezone.utc)
    ttl = settings.access_token_ttl_seconds
    claims = {
        "sub": str(user_id),
        "jti": jti,
        "iat": now,
        "exp": now + timedelta(seconds=ttl),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
    }
    token = jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=JWT_ALGORITHM)
    return token, ttl


def decode_access_token(token: str, settings: Settings) -> dict:
    return jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=[JWT_ALGORITHM],  # pinned; rejects "none" and algorithm confusion
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": REQUIRED_CLAIMS},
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
    display_name: str | None = Field(default=None, max_length=100)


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
    display_name: str | None
    created_at: datetime
```

=== FILE: app/repository.py ===
```python
import asyncpg

# Every query below uses asyncpg positional parameters ($1, $2, ...).
# No SQL is built with string formatting or concatenation.


async def insert_user(
    pool: asyncpg.Pool,
    email: str,
    password_hash: str,
    display_name: str | None,
) -> asyncpg.Record:
    return await pool.fetchrow(
        """
        INSERT INTO users (email, password_hash, display_name)
        VALUES ($1, $2, $3)
        RETURNING id, email, display_name, created_at
        """,
        email,
        password_hash,
        display_name,
    )


async def get_user_by_email(pool: asyncpg.Pool, email: str) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, email, password_hash, display_name, created_at FROM users WHERE email = $1",
        email,
    )


async def get_user_by_id(pool: asyncpg.Pool, user_id: int) -> asyncpg.Record | None:
    return await pool.fetchrow(
        "SELECT id, email, display_name, created_at FROM users WHERE id = $1",
        user_id,
    )


async def update_password_hash(pool: asyncpg.Pool, user_id: int, password_hash: str) -> None:
    await pool.execute(
        "UPDATE users SET password_hash = $2 WHERE id = $1",
        user_id,
        password_hash,
    )
```

=== FILE: app/main.py ===
```python
import logging
import uuid
from contextlib import asynccontextmanager

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.exceptions import RedisError

from app import cache, db, repository, security
from app.config import get_settings
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

logger = logging.getLogger("auth-service")
USER_CACHE_TTL_SECONDS = 60


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    app.state.db = await db.create_pool(settings)
    app.state.redis = cache.create_redis(settings)
    try:
        yield
    finally:
        await app.state.redis.aclose()
        await app.state.db.close()


_docs_enabled = get_settings().enable_docs

app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


async def _dependency_unavailable(request: Request, exc: Exception) -> JSONResponse:
    # Log the exception type only; avoid leaking connection strings or internals.
    logger.error("dependency failure: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Service temporarily unavailable"})


for _exc_type in (RedisError, asyncpg.PostgresError, asyncpg.InterfaceError):
    app.add_exception_handler(_exc_type, _dependency_unavailable)


def _to_user_response(row) -> UserResponse:
    return UserResponse(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        created_at=row["created_at"],
    )


def _invalid_credentials() -> HTTPException:
    return HTTPException(status_code=401, detail="Invalid credentials")


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: process is up. Does not touch dependencies."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> dict:
    """Readiness: verifies PostgreSQL and Redis connectivity."""
    await request.app.state.db.fetchval("SELECT 1")
    await request.app.state.redis.ping()
    return {"status": "ready"}


@app.post("/register", status_code=201, response_model=UserResponse)
async def register(body: RegisterRequest, request: Request) -> UserResponse:
    pool = request.app.state.db
    email = body.email.lower()
    password_hash = security.hash_password(body.password)
    try:
        row = await repository.insert_user(pool, email, password_hash, body.display_name)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Email already registered")
    return _to_user_response(row)


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request) -> TokenResponse:
    pool = request.app.state.db
    settings = request.app.state.settings
    redis = request.app.state.redis
    email = body.email.lower()

    row = await repository.get_user_by_email(pool, email)
    if row is None:
        security.burn_verification_time(body.password)
        raise _invalid_credentials()

    if not security.verify_password(row["password_hash"], body.password):
        raise _invalid_credentials()

    if security.needs_rehash(row["password_hash"]):
        await repository.update_password_hash(pool, row["id"], security.hash_password(body.password))

    jti = uuid.uuid4().hex
    token, ttl = security.issue_access_token(row["id"], jti, settings)

    # Server-side session record enables revocation and is bounded by token TTL.
    await redis.set(cache.session_key(jti), str(row["id"]), ex=ttl)

    return TokenResponse(access_token=token, expires_in=ttl)


bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> UserResponse:
    if credentials is None:
        raise _unauthorized()

    settings = request.app.state.settings
    redis = request.app.state.redis

    try:
        claims = security.decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized()

    sub = claims["sub"]
    # Session must still exist in Redis (supports revocation and TTL-based expiry).
    if await redis.get(cache.session_key(claims["jti"])) != sub:
        raise _unauthorized()

    user_id = int(sub)

    cached = await redis.get(cache.user_key(user_id))
    if cached is not None:
        return UserResponse.model_validate_json(cached)

    row = await repository.get_user_by_id(request.app.state.db, user_id)
    if row is None:
        raise _unauthorized()

    user = _to_user_response(row)
    await redis.set(cache.user_key(user_id), user.model_dump_json(), ex=USER_CACHE_TTL_SECONDS)
    return user


@app.get("/me", response_model=UserResponse)
async def me(current_user: UserResponse = Depends(get_current_user)) -> UserResponse:
    return current_user
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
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

=== FILE: k8s/configmap.yaml ===
```yaml
# Non-secret configuration only. Secrets live in the auth-service-secrets Secret.
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "auth-api"
  ACCESS_TOKEN_TTL_SECONDS: "900"
  DB_POOL_MAX_SIZE: "10"
  ENABLE_DOCS: "false"
```

=== FILE: k8s/create-secret.sh ===
```bash
#!/usr/bin/env bash
# Creates or updates the auth-service-secrets Secret without writing any
# secret material to git. Run from a trusted workstation or CI runner.
#
# Usage:
#   export DATABASE_URL='postgresql://auth_user:<pw>@postgres.auth.svc:5432/auth?sslmode=verify-full'
#   export REDIS_URL='rediss://:<pw>@redis.auth.svc:6380/0'
#   ./create-secret.sh
#
# If JWT_SECRET is not exported, a random 48-byte value is generated.
# Rotating JWT_SECRET invalidates all outstanding access tokens.
set -euo pipefail

NAMESPACE="${NAMESPACE:-auth}"
: "${DATABASE_URL:?export DATABASE_URL before running}"
: "${REDIS_URL:?export REDIS_URL before running}"
JWT_SECRET="${JWT_SECRET:-$(openssl rand -base64 48 | tr -d '\n')}"

kubectl -n "${NAMESPACE}" create secret generic auth-service-secrets \
  --from-literal=DATABASE_URL="${DATABASE_URL}" \
  --from-literal=REDIS_URL="${REDIS_URL}" \
  --from-literal=JWT_SECRET="${JWT_SECRET}" \
  --dry-run=client -o yaml | kubectl apply -f -

unset JWT_SECRET
echo "Secret auth-service-secrets applied to namespace ${NAMESPACE}."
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
          image: registry.example.com/auth-service:1.0.0  # replace with your registry; pin by digest in production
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
      terminationGracePeriodSeconds: 30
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
# ---------------------------------------------------------------------------
# 1. Default deny: all ingress and egress in the namespace is blocked.
# ---------------------------------------------------------------------------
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
# ---------------------------------------------------------------------------
# 2. auth-service ingress: only the ingress controller namespace and pods
#    explicitly labeled as authorized clients may reach port 8000.
#    To authorize an app pod, add the label: auth-service-client: "true"
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-ingress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: auth-service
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
        - podSelector:
            matchLabels:
              auth-service-client: "true"
      ports:
        - protocol: TCP
          port: 8000
---
# ---------------------------------------------------------------------------
# 3. auth-service egress: DNS, PostgreSQL, and Redis only.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: auth-service-egress
  namespace: auth
spec:
  podSelector:
    matchLabels:
      app: auth-service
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
# ---------------------------------------------------------------------------
# 4. PostgreSQL ingress: only auth-service pods.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress-from-auth-only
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
# ---------------------------------------------------------------------------
# 5. Redis ingress: only auth-service pods.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: redis-ingress-from-auth-only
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

## Deployment notes

- **Secrets:** Run `k8s/create-secret.sh` to create `auth-service-secrets`. Nothing secret is stored in the repository. The application fails to start if `DATABASE_URL`, `REDIS_URL`, or `JWT_SECRET` is missing, and rejects a `JWT_SECRET` shorter than 32 characters.
- **Build and apply order:** `kubectl apply -f k8s/namespace.yaml`, then run the secret script, then apply the remaining manifests. Build the image with `docker build -t registry.example.com/auth-service:1.0.0 .`.
- **Database and cache:** The manifests assume in-cluster pods labeled `app: postgres` and `app: redis` in the `auth` namespace. For managed databases outside the cluster, replace the pod selectors in the egress and ingress policies with `ipBlock` CIDRs for the database and cache endpoints.
- **NetworkPolicy enforcement:** Policies only take effect if your CNI enforces them (for example Calico, Cilium, or the GKE/AKS dataplanes). The DNS rule assumes the standard `k8s-app: kube-dns` label.
- **Schema DDL:** The app runs `CREATE TABLE IF NOT EXISTS` at startup for brevity. For production, move DDL into a migration Job under a separate role and grant the runtime role only DML privileges.
- **Dependency currency:** The pins were chosen as recent stable releases, but advisories change over time. Run `pip-audit` in CI and re-pin before each release. For stronger supply-chain assurance, generate hashes with `pip-compile --generate-hashes` and install with `--require-hashes`.
- **Image hardening:** Pin the base image by digest, and consider `gcr.io/distroless/python3` as the runtime stage if your team can drop the shell-based build workflow.
- **Rate limiting:** Login brute-force protection is not included. Add it at the ingress layer or as a Redis-backed limiter before production use.