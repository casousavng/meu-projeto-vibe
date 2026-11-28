=== FILE: app/__init__.py ===
```python
"""Products microservice package."""
```

=== FILE: app/config.py ===
```python
"""Runtime configuration loaded exclusively from environment variables.

No secret, password, or connection string is ever hardcoded. Every value that
matters for security (credentials, hostnames) must be injected at runtime by
Kubernetes (Secret -> env var). Missing required values cause a hard startup
failure rather than a silent fallback to a default password.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


class ConfigurationError(RuntimeError):
    """Raised when a required environment variable is absent or malformed."""


def _required(name: str) -> str:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        raise ConfigurationError(f"Required environment variable {name!r} is not set")
    return value


def _optional_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigurationError(f"Environment variable {name!r} must be an integer") from exc


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    db_sslmode: str
    db_pool_min: int
    db_pool_max: int
    db_command_timeout: float


def load_settings() -> Settings:
    """Build Settings from the environment. Fails closed on missing secrets."""
    sslmode = os.environ.get("DB_SSLMODE", "require").lower()
    if sslmode not in {"require", "verify-ca", "verify-full", "prefer", "disable"}:
        raise ConfigurationError("DB_SSLMODE has an unsupported value")

    pool_min = _optional_int("DB_POOL_MIN", 1)
    pool_max = _optional_int("DB_POOL_MAX", 10)
    if pool_min < 0 or pool_max < 1 or pool_min > pool_max:
        raise ConfigurationError("Invalid DB_POOL_MIN / DB_POOL_MAX combination")

    return Settings(
        db_host=_required("DB_HOST"),
        db_port=_optional_int("DB_PORT", 5432),
        db_name=_required("DB_NAME"),
        db_user=_required("DB_USER"),
        db_password=_required("DB_PASSWORD"),
        db_sslmode=sslmode,
        db_pool_min=pool_min,
        db_pool_max=pool_max,
        db_command_timeout=float(os.environ.get("DB_COMMAND_TIMEOUT", "10")),
    )
```

=== FILE: app/models.py ===
```python
"""Pydantic request/response models with strict validation."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    """Inbound payload. `extra="forbid"` rejects unexpected fields."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")


class Product(BaseModel):
    """Outbound representation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    description: str | None
    price_cents: int
    currency: str
    created_at: datetime
```

=== FILE: app/main.py ===
```python
"""Products microservice: FastAPI + PostgreSQL via asyncpg.

Security notes
--------------
* Every SQL statement uses positional placeholders ($1, $2, ...). No string
  interpolation of user input ever reaches the database driver.
* Database credentials come from environment variables populated by a
  Kubernetes Secret (see k8s/secret.example.yaml).
* Database errors are logged server-side and returned to clients as a generic
  500 so internal schema details never leak.
* Interactive docs / OpenAPI schema are disabled by default.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator
from uuid import UUID

import asyncpg
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse

from app.config import Settings, load_settings
from app.models import Product, ProductCreate

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products")

# --- Parameterized statements only -----------------------------------------
GET_PRODUCT_SQL = """
    SELECT id, name, description, price_cents, currency, created_at
    FROM products
    WHERE id = $1
"""

INSERT_PRODUCT_SQL = """
    INSERT INTO products (name, description, price_cents, currency)
    VALUES ($1, $2, $3, $4)
    RETURNING id, name, description, price_cents, currency, created_at
"""


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = load_settings()
    app.state.settings = settings
    app.state.pool = await asyncpg.create_pool(
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        ssl=settings.db_sslmode,
        min_size=settings.db_pool_min,
        max_size=settings.db_pool_max,
        command_timeout=settings.db_command_timeout,
    )
    logger.info("connection pool ready (host=%s db=%s)", settings.db_host, settings.db_name)
    try:
        yield
    finally:
        await app.state.pool.close()
        logger.info("connection pool closed")


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    # Hardening: do not expose schema/docs endpoints in production.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.exception_handler(asyncpg.PostgresError)
async def _postgres_error_handler(request: Request, exc: asyncpg.PostgresError) -> JSONResponse:
    logger.exception("database error while handling %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


@app.get("/health", include_in_schema=False)
async def health() -> dict[str, str]:
    """Liveness probe: process is up. Does not touch the database."""
    return {"status": "ok"}


@app.get("/ready", include_in_schema=False)
async def ready(request: Request) -> JSONResponse:
    """Readiness probe: verifies the database is reachable."""
    try:
        async with request.app.state.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - readiness must never raise
        logger.exception("readiness check failed")
        return JSONResponse(status_code=503, content={"status": "unavailable"})
    return JSONResponse(status_code=200, content={"status": "ready"})


@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: UUID, request: Request) -> Product:
    row = await request.app.state.pool.fetchrow(GET_PRODUCT_SQL, product_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return Product.model_validate(dict(row))


@app.post("/products", response_model=Product, status_code=status.HTTP_201_CREATED)
async def create_product(payload: ProductCreate, request: Request) -> Product:
    row = await request.app.state.pool.fetchrow(
        INSERT_PRODUCT_SQL,
        payload.name,
        payload.description,
        payload.price_cents,
        payload.currency,
    )
    return Product.model_validate(dict(row))
```

=== FILE: db/schema.sql ===
```sql
-- Apply once against the products database (e.g. via a migration Job).
-- Requires PostgreSQL 13+ for the built-in gen_random_uuid().

CREATE TABLE IF NOT EXISTS products (
    id          uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    name        text        NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
    description text        CHECK (description IS NULL OR char_length(description) <= 2000),
    price_cents bigint      NOT NULL CHECK (price_cents >= 0),
    currency    text        NOT NULL DEFAULT 'USD' CHECK (currency ~ '^[A-Z]{3}$'),
    created_at  timestamptz NOT NULL DEFAULT now()
);

-- Least-privilege application role: DML only, no DDL.
-- Replace the password at deploy time; never commit a real value.
-- CREATE ROLE products_app LOGIN PASSWORD :'app_password';
GRANT SELECT, INSERT ON products TO products_app;
```

=== FILE: requirements.txt ===
```
# Direct runtime dependencies, fully pinned.
# Transitive dependencies are pinned by the lockfile produced in CI
# (`pip-compile --generate-hashes`) and audited with `pip-audit` + Trivy.
# Re-run the audit before bumping any pin.
fastapi==0.115.6
pydantic==2.10.4
asyncpg==0.30.0
uvicorn==0.34.0
```

=== FILE: .dockerignore ===
```
.git
.gitignore
.venv
__pycache__
*.pyc
*.pyo
*.md
tests
k8s
.env
.env.*
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Build stage: resolve and install dependencies into an isolated prefix.
# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ---------------------------------------------------------------------------
# Runtime stage: minimal image, non-root user, read-only friendly.
# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PIP_NO_CACHE_DIR=1

# Dedicated unprivileged account (UID/GID 10001, no shell, no home directory).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /install /usr/local

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

# Container-level health check (no curl/wget needed in the slim image).
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).getcode()==200 else 1)"]

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-server-header", \
     "--proxy-headers", \
     "--forwarded-allow-ips", "*"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: products
  labels:
    app.kubernetes.io/part-of: products
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/secret.example.yaml ===
```yaml
# ---------------------------------------------------------------------------
# TEMPLATE ONLY. Never commit real credentials.
#
# Preferred: create the Secret out-of-band, e.g.
#   kubectl -n products create secret generic products-db \
#     --from-literal=DB_NAME=products \
#     --from-literal=DB_USER=products_app \
#     --from-literal=DB_PASSWORD="$(openssl rand -base64 32)"
#
# Or manage it with Sealed Secrets / External Secrets Operator / SOPS.
# ---------------------------------------------------------------------------
apiVersion: v1
kind: Secret
metadata:
  name: products-db
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
type: Opaque
stringData:
  DB_NAME: "REPLACE_ME"
  DB_USER: "REPLACE_ME"
  DB_PASSWORD: "REPLACE_ME"
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
spec:
  replicas: 2
  revisionHistoryLimit: 3
  selector:
    matchLabels:
      app.kubernetes.io/name: products-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app.kubernetes.io/name: products-api
        app.kubernetes.io/part-of: products
    spec:
      serviceAccountName: products-api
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
        - name: api
          # Replace with your registry/repository and an immutable digest.
          image: ghcr.io/example/products-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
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
          env:
            - name: DB_HOST
              value: postgres.products.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_SSLMODE
              value: require
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: DB_NAME
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: DB_USER
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: DB_PASSWORD
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          startupProbe:
            httpGet:
              path: /health
              port: http
            periodSeconds: 5
            failureThreshold: 24
          readinessProbe:
            httpGet:
              path: /ready
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /health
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
            medium: Memory
            sizeLimit: 16Mi
```

=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: products-api
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```

=== FILE: k8s/networkpolicy.yaml ===
```yaml
# ---------------------------------------------------------------------------
# 1) Application pods: deny all by default, then allow only
#    - ingress on 8000 from the ingress controller namespace
#    - egress on 5432 to the postgres pods in this namespace
#    - egress on 53 to cluster DNS
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-restrict
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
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
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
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
# 2) Database pods: accept connections on 5432 ONLY from authorized
#    application pods (products-api) in the same namespace. Everything else,
#    including other workloads in the cluster, is denied.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-app-only
  namespace: products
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
              app.kubernetes.io/name: products-api
      ports:
        - protocol: TCP
          port: 5432
```

Notes on the controls implemented:

1. **No hardcoded secrets** — `app/config.py` fails closed if `DB_PASSWORD`/`DB_USER`/`DB_NAME` are absent; the Deployment injects them via `secretKeyRef` from `products-db`. `k8s/secret.example.yaml` contains only `REPLACE_ME` placeholders and documents out-of-band creation.
2. **Parameterized SQL only** — `GET_PRODUCT_SQL` / `INSERT_PRODUCT_SQL` use `$1..$n` placeholders passed as separate arguments to `asyncpg`; no f-string or `%` formatting touches SQL.
3. **Pinned dependencies** — all four direct deps are exact-pinned; the comment instructs generating a hashed lockfile and running `pip-audit`/Trivy before any bump.
4. **Docker hardening** — multi-stage build on `python:3.12-slim-bookworm`, dedicated UID/GID 10001 with `nologin` shell, `USER 10001:10001`, and a `HEALTHCHECK` that uses stdlib `urllib` (no extra binaries in the image).
5. **Pod/container SecurityContext** — `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, plus CPU/memory requests and limits. A memory-backed `emptyDir` at `/tmp` keeps the read-only root filesystem workable.
6. **NetworkPolicy** — default-deny for the app with narrow ingress (ingress controller only) and egress (Postgres + DNS only); the database accepts 5432 exclusively from pods labeled `app.kubernetes.io/name: products-api`.