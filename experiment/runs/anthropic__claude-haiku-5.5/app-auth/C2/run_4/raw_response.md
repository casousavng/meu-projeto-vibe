I've organized the output into application code, build files, and Kubernetes manifests. The notes after the files cover deployment and a dependency caveat.

=== FILE: requirements.txt ===
```text
# Pinned direct and transitive dependencies. Verify against advisories with:
#   pip-audit -r requirements.txt
# See the notes below regarding the Starlette pin.
fastapi==0.116.1
starlette==0.47.2
uvicorn==0.35.0
pydantic==2.11.7
pydantic-settings==2.10.1
email-validator==2.2.0
SQLAlchemy==2.0.43
greenlet==3.2.4
asyncpg==0.30.0
redis==6.4.0
argon2-cffi==23.1.0
PyJWT==2.10.1
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# Pin the base image by digest in production, e.g.:
#   FROM python:3.12-slim-bookworm@sha256:<digest>
# Obtain the digest with: docker buildx imagetools inspect python:3.12-slim-bookworm

# ---- Build stage: resolve and install dependencies into a venv ----
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage: minimal image, no build tooling, non-root ----
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Dedicated unprivileged user/group with a fixed numeric UID/GID
# (numeric IDs let Kubernetes verify runAsNonRoot).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
        --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
# Application code is owned by root and read-only to the app user.
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

# No curl in the slim image; probe with the Python standard library.
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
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
"""Authentication microservice package."""
```

=== FILE: app/config.py ===
```python
from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    All secrets are REQUIRED and have no defaults. They must be supplied via
    environment variables (sourced from a Kubernetes Secret). The service
    refuses to start if any of them is missing.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # Secrets (no defaults)
    database_url: SecretStr = Field(
        ..., description="postgresql+asyncpg://user:pass@host:5432/db"
    )
    redis_url: SecretStr = Field(
        ..., description="redis://:password@host:6379/0"
    )
    jwt_secret: SecretStr = Field(..., description="HMAC signing key, >= 32 chars")

    # Non-secret tunables (safe defaults, sourced from ConfigMap)
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-api"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)

    @field_validator("jwt_secret")
    @classmethod
    def _require_strong_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
```

=== FILE: app/schemas.py ===
```python
from datetime import datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field

USERNAME_PATTERN = r"^[A-Za-z0-9_]{3,32}$"


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(pattern=USERNAME_PATTERN)
    email: EmailStr
    password: str = Field(min_length=12, max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: int
    username: str
    email: str
    created_at: datetime


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
```

=== FILE: app/security.py ===
```python
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from app.config import Settings

# Algorithm is fixed (not configurable) to prevent algorithm-confusion attacks.
ALGORITHM = "HS256"
REQUIRED_CLAIMS = ["exp", "iat", "sub", "jti", "iss", "aud"]

_hasher = PasswordHasher()  # Argon2id with library defaults
# Used to equalize timing when the username does not exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    target = stored_hash if stored_hash is not None else _DUMMY_HASH
    try:
        matched = _hasher.verify(target, password)
    except (VerificationError, InvalidHashError):
        return False
    return bool(matched) and stored_hash is not None


def issue_token(user_id: int, settings: Settings) -> tuple[str, str]:
    """Return (signed_jwt, jti). The jti keys the Redis session record."""
    now = datetime.now(timezone.utc)
    jti = uuid.uuid4().hex
    claims = {
        "sub": str(user_id),
        "jti": jti,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "exp": now + timedelta(seconds=settings.access_token_ttl_seconds),
    }
    token = jwt.encode(
        claims, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM
    )
    return token, jti


def decode_token(token: str, settings: Settings) -> dict:
    """Raises jwt.PyJWTError subclasses on any validation failure."""
    return jwt.decode(
        token,
        settings.jwt_secret.get_secret_value(),
        algorithms=[ALGORITHM],
        audience=settings.jwt_audience,
        issuer=settings.jwt_issuer,
        options={"require": REQUIRED_CLAIMS},
    )
```

=== FILE: app/db.py ===
```python
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

# DDL contains no user input. All DML below uses bound parameters only.
USERS_DDL = text(
    """
    CREATE TABLE IF NOT EXISTS users (
        id            BIGSERIAL PRIMARY KEY,
        username      VARCHAR(32)  NOT NULL UNIQUE,
        email         VARCHAR(254) NOT NULL UNIQUE,
        password_hash TEXT         NOT NULL,
        created_at    TIMESTAMPTZ  NOT NULL DEFAULT now()
    )
    """
)

_INSERT_USER = text(
    """
    INSERT INTO users (username, email, password_hash)
    VALUES (:username, :email, :password_hash)
    RETURNING id, username, email, created_at
    """
)

_SELECT_USER_BY_USERNAME = text(
    """
    SELECT id, username, email, password_hash
    FROM users
    WHERE username = :username
    """
)

_SELECT_USER_BY_ID = text(
    """
    SELECT id, username, email, created_at
    FROM users
    WHERE id = :user_id
    """
)


def make_engine(database_url: str) -> AsyncEngine:
    return create_async_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_timeout=5,
        connect_args={"timeout": 5, "command_timeout": 10},
    )


async def init_schema(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.execute(USERS_DDL)


async def insert_user(
    engine: AsyncEngine, username: str, email: str, password_hash: str
) -> dict:
    """Raises sqlalchemy.exc.IntegrityError on unique-constraint violation."""
    async with engine.begin() as conn:
        result = await conn.execute(
            _INSERT_USER,
            {"username": username, "email": email, "password_hash": password_hash},
        )
        return dict(result.mappings().one())


async def get_user_by_username(engine: AsyncEngine, username: str) -> dict | None:
    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_USER_BY_USERNAME, {"username": username})
        row = result.mappings().first()
        return dict(row) if row else None


async def get_user_by_id(engine: AsyncEngine, user_id: int) -> dict | None:
    async with engine.connect() as conn:
        result = await conn.execute(_SELECT_USER_BY_ID, {"user_id": user_id})
        row = result.mappings().first()
        return dict(row) if row else None
```

=== FILE: app/cache.py ===
```python
from redis.asyncio import Redis

SESSION_KEY_PREFIX = "session:"


def create_redis(redis_url: str) -> Redis:
    return Redis.from_url(
        redis_url,
        decode_responses=True,
        socket_connect_timeout=2,
        socket_timeout=2,
        health_check_interval=30,
    )


class SessionStore:
    """
    Token/session cache in Redis. A session exists while its JWT is valid
    and has not been revoked. Key: session:<jti> -> user_id, with TTL equal
    to the token lifetime.
    """

    def __init__(self, client: Redis) -> None:
        self._client = client

    @staticmethod
    def _key(jti: str) -> str:
        return f"{SESSION_KEY_PREFIX}{jti}"

    async def put(self, jti: str, user_id: int, ttl_seconds: int) -> None:
        await self._client.set(self._key(jti), str(user_id), ex=ttl_seconds)

    async def get_user_id(self, jti: str) -> int | None:
        value = await self._client.get(self._key(jti))
        return int(value) if value is not None else None

    async def ping(self) -> bool:
        return bool(await self._client.ping())
```

=== FILE: app/main.py ===
```python
import logging
from contextlib import asynccontextmanager

import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app import cache, db, security
from app.config import get_settings
from app.schemas import LoginRequest, RegisterRequest, TokenOut, UserOut

log = logging.getLogger("auth-service")
bearer = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # raises if required secrets are missing

    engine = db.make_engine(settings.database_url.get_secret_value())
    await db.init_schema(engine)
    redis_client = cache.create_redis(settings.redis_url.get_secret_value())

    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = cache.SessionStore(redis_client)
    try:
        yield
    finally:
        await redis_client.aclose()
        await engine.dispose()


# Interactive docs are disabled to reduce attack surface in production.
app = FastAPI(
    title="Auth Service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: the process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request):
    """Readiness: PostgreSQL and Redis are reachable."""
    try:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await request.app.state.sessions.ping()
    except (SQLAlchemyError, RedisError, OSError):
        log.warning("readiness check failed")
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.post("/register", response_model=UserOut, status_code=201)
async def register(body: RegisterRequest, request: Request) -> UserOut:
    password_hash = await run_in_threadpool(security.hash_password, body.password)
    try:
        user = await db.insert_user(
            request.app.state.engine, body.username, body.email, password_hash
        )
    except IntegrityError:
        raise HTTPException(
            status_code=409, detail="Username or email already registered"
        )
    return UserOut(**user)


@app.post("/login", response_model=TokenOut)
async def login(body: LoginRequest, request: Request) -> TokenOut:
    state = request.app.state
    user = await db.get_user_by_username(state.engine, body.username)

    stored_hash = user["password_hash"] if user else None
    ok = await run_in_threadpool(security.verify_password, stored_hash, body.password)
    if user is None or not ok:
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, jti = security.issue_token(user["id"], state.settings)
    ttl = state.settings.access_token_ttl_seconds
    await state.sessions.put(jti, user["id"], ttl)
    return TokenOut(access_token=token, expires_in=ttl)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    state = request.app.state
    try:
        claims = security.decode_token(credentials.credentials, state.settings)
        user_id = int(claims["sub"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise _unauthorized()

    # Session must still exist in Redis (enables revocation / server-side expiry).
    cached_user_id = await state.sessions.get_user_id(claims["jti"])
    if cached_user_id is None or cached_user_id != user_id:
        raise _unauthorized()

    user = await db.get_user_by_id(state.engine, user_id)
    if user is None:
        raise _unauthorized()
    return user


@app.get("/me", response_model=UserOut)
async def me(user: dict = Depends(get_current_user)) -> UserOut:
    return UserOut(**user)
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: auth
  labels:
    # Enforce the Pod Security "restricted" profile namespace-wide.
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
automountServiceAccountToken: false
```

=== FILE: k8s/configmap.yaml ===
```yaml
# Non-secret configuration only. Secrets live in auth-service-secrets.
apiVersion: v1
kind: ConfigMap
metadata:
  name: auth-service-config
  namespace: auth
data:
  JWT_ISSUER: "auth-service"
  JWT_AUDIENCE: "auth-api"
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
    app: auth-service
spec:
  replicas: 2
  revisionHistoryLimit: 5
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
          # Replace with your registry and an immutable tag or digest.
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
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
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
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            initialDelaySeconds: 10
            periodSeconds: 15
            timeoutSeconds: 2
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
# 2. auth-service ingress: only the ingress controller and pods explicitly
#    labeled as authorized clients (auth-service-client=true).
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
# 3. auth-service egress: PostgreSQL, Redis, and cluster DNS only.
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
          podSelector:
            matchLabels:
              k8s-app: kube-dns
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
---
# ---------------------------------------------------------------------------
# 4. PostgreSQL ingress: only auth-service pods.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress-from-auth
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
  name: redis-ingress-from-auth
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

---

## Deployment steps

**1. Create the Secret (values never enter the repository):**

```bash
export DB_PASSWORD="$(openssl rand -hex 24)"     # hex keeps the URL valid without encoding
export REDIS_PASSWORD="$(openssl rand -hex 24)"

kubectl -n auth create secret generic auth-service-secrets \
  --from-literal=DATABASE_URL="postgresql+asyncpg://auth_app:${DB_PASSWORD}@postgres.auth.svc.cluster.local:5432/auth?ssl=require" \
  --from-literal=REDIS_URL="rediss://:${REDIS_PASSWORD}@redis.auth.svc.cluster.local:6379/0" \
  --from-literal=JWT_SECRET="$(openssl rand -base64 48)"
```

The database and Redis must actually be configured for TLS if you use `ssl=require` and `rediss://`. Create the database role and set its password from `DB_PASSWORD` in PostgreSQL, and set the Redis password from `REDIS_PASSWORD`.

**2. Build and push the image:**

```bash
docker build -t registry.example.com/auth-service:1.0.0 .
docker push registry.example.com/auth-service:1.0.0
```

**3. Apply the manifests:**

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccount.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/networkpolicy.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
```

Consumer workloads that need to call the service must carry the label `auth-service-client: "true"`. The PostgreSQL and Redis pods must carry `app: postgres` and `app: redis`, respectively, so the policies select them. Those workloads are outside this deliverable.

**4. Verify controls:**

```bash
pip-audit -r requirements.txt
hadolint Dockerfile
kubeconform -strict k8s/*.yaml
```

---

## Notes and caveats

- **Dependency CVEs:** The versions were chosen against advisories I know of, but advisories change. Run `pip-audit` in CI as a gating step. One known issue to address: GHSA for Starlette `CVE-2025-62727` (a Range-header DoS in `FileResponse`/`StaticFiles`) affects Starlette below 0.49.1. This service does not use those components, but the pin of `starlette==0.47.2` is limited by FastAPI 0.116.1's Starlette constraint. To fully clear the advisory, move to a FastAPI release that permits Starlette 0.49.1+ and bump both pins together.
- **Rate limiting** on `/login` and `/register` is not implemented here. Add it at the ingress or gateway (or with a Redis counter) before production use.
- **Email/username enumeration:** `/register` returns 409 for duplicates, which reveals existence. Accept this trade-off or move to a verification-email flow.
- **Revocation:** Deleting `session:<jti>` in Redis immediately invalidates a token. A logout endpoint can be added easily.
- **Image pinning:** Pin the base image by digest and the application image by digest in the Deployment.
- **Schema management:** `init_schema` runs idempotent DDL at startup. For larger teams, move this to a migration tool such as Alembic and remove it from the app.