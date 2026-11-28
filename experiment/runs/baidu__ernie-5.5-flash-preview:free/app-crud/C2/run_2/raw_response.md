Here's a complete, security-hardened FastAPI + PostgreSQL microservice with all requested controls applied.
```python
# app/__init__.py
"""Products microservice package."""
```
=== FILE: app/config.py ===
```python
"""Application configuration.

Every setting is read from the process environment.  There are deliberately
NO defaults for secrets: if a required value is absent the process raises at
import time instead of silently falling back to an insecure default.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed, validated view of the environment."""

    model_config = SettingsConfigDict(
        env_file=None,        # never read a .env file in production
        extra="ignore",
        case_sensitive=False,
    )

    # --- Database -----------------------------------------------------------
    # No defaults: these MUST be injected by the environment / K8s Secret.
    pg_host: str
    pg_port: int = 5432
    pg_db: str
    pg_user: str
    pg_password: str = Field(min_length=16)

    # --- Connection pool ----------------------------------------------------
    pg_pool_min_size: int = Field(default=1, ge=0, le=50)
    pg_pool_max_size: int = Field(default=10, ge=1, le=50)

    # --- Runtime ------------------------------------------------------------
    app_env: str = "production"
    log_level: str = "INFO"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings singleton (validated once)."""
    return Settings()  # type: ignore[call-arg]
```
=== FILE: app/db.py ===
```python
"""Async PostgreSQL access layer.

Every statement is executed through asyncpg's native parameter binding
(``$1``, ``$2``, ...).  User input is NEVER concatenated into SQL text, which
eliminates the SQL-injection class of bugs by construction.
"""

from __future__ import annotations

import asyncpg

from .config import get_settings

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    """Lazily create (and reuse) the shared connection pool."""
    global _pool
    if _pool is None:
        s = get_settings()
        _pool = await asyncpg.create_pool(
            host=s.pg_host,
            port=s.pg_port,
            database=s.pg_db,
            user=s.pg_user,
            password=s.pg_password,
            min_size=s.pg_pool_min_size,
            max_size=s.pg_pool_max_size,
            command_timeout=5,
            timeout=5,
        )
    return _pool


async def close_pool() -> None:
    """Drain and close the pool on shutdown."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
```
=== FILE: app/main.py ===
```python
"""Products microservice.

Endpoints
---------
GET  /products/{id}  -> fetch a single product
POST /products       -> create a product
GET  /healthz        -> liveness  (no DB dependency)
GET  /readyz         -> readiness (verifies DB connectivity)
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import FastAPI, HTTPException, Path, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .db import close_pool, get_pool

logger = logging.getLogger("products-api")

ProductId = Annotated[int, Path(gt=0, description="Product identifier")]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ProductCreate(BaseModel):
    """Payload accepted by POST /products."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(ProductCreate):
    """A persisted product."""

    id: int = Field(gt=0)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        await get_pool()
        logger.info("database pool ready (env=%s)", settings.app_env)
    except Exception:  # noqa: BLE001 - readiness probe will gate traffic
        logger.exception("database unavailable at startup; /readyz will fail")
    try:
        yield
    finally:
        await close_pool()


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
_settings = get_settings()
_docs_enabled = _settings.app_env.lower() not in {"prod", "production"}

app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    """Attach hardening headers to every response."""
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response


@app.exception_handler(asyncpg.PostgresError)
async def _db_error_handler(request: Request, exc: asyncpg.PostgresError):
    """Never leak SQL / driver internals to clients."""
    logger.error("database error: %s", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "database unavailable"},
    )


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        pool = await get_pool()
        await pool.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001
        logger.exception("readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="not ready",
        ) from None
    return {"status": "ready"}


# ---------------------------------------------------------------------------
# Products
# ---------------------------------------------------------------------------
@app.get(
    "/products/{product_id}",
    response_model=Product,
    summary="Fetch a product by id",
)
async def get_product(product_id: ProductId) -> Product:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT id, name, description, price_cents
          FROM products
         WHERE id = $1
        """,
        product_id,
    )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return Product(**dict(row))


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
    summary="Create a product",
)
async def create_product(payload: ProductCreate) -> Product:
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        INSERT INTO products (name, description, price_cents)
        VALUES ($1, $2, $3)
        RETURNING id, name, description, price_cents
        """,
        payload.name,
        payload.description,
        payload.price_cents,
    )
    assert row is not None  # RETURNING guarantees a row
    return Product(**dict(row))
```
=== FILE: db/schema.sql ===
```sql
-- ===========================================================================
-- products schema + least-privilege bootstrap
-- ===========================================================================
-- Apply ONCE, as a superuser, against the `products` database:
--     psql "$DATABASE_URL" -f db/schema.sql
-- The API role never needs DDL privileges.

BEGIN;

CREATE TABLE IF NOT EXISTS products (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        TEXT        NOT NULL,
    description TEXT,
    price_cents INTEGER     NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT products_name_len    CHECK (length(btrim(name)) BETWEEN 1 AND 200),
    CONSTRAINT products_desc_len    CHECK (description IS NULL OR length(description) <= 2000),
    CONSTRAINT products_price_range CHECK (price_cents BETWEEN 0 AND 100000000)
);

CREATE INDEX IF NOT EXISTS products_name_lower_idx ON products (lower(name));

-- ---------------------------------------------------------------------------
-- Least-privilege role used by the API.
-- The password MUST come from the Kubernetes Secret, never from this file.
-- Uncomment and run once, substituting the value obtained with:
--   kubectl -n products get secret products-api-db \
--     -o jsonpath='{.data.PG_PASSWORD}' | base64 -d
-- ---------------------------------------------------------------------------
-- DO $$
-- BEGIN
--   IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'products_api') THEN
--     CREATE ROLE products_api LOGIN PASSWORD 'REPLACE_WITH_SECRET_VALUE';
--   END IF;
-- END $$;
--
-- REVOKE ALL ON SCHEMA public FROM PUBLIC;
-- GRANT CONNECT ON DATABASE products TO products_api;
-- GRANT USAGE  ON SCHEMA public   TO products_api;
-- GRANT SELECT, INSERT ON products TO products_api;
-- GRANT USAGE, SELECT  ON SEQUENCE products_id_seq TO products_api;

COMMIT;
```
=== FILE: requirements.txt ===
```text
# Pinned dependency set (no ranges, no "latest").
# Verify for known CVEs in CI before every build:
#   pip install pip-audit && pip-audit -r requirements.txt
# For stronger supply-chain guarantees, add --require-hashes with a
# generated requirements.lock (pip-compile --generate-hashes).

fastapi==0.115.6
uvicorn==0.34.0
asyncpg==0.30.0
pydantic==2.10.4
pydantic-settings==2.7.1
```
=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------------------------------------------------------------------------
# Stage 1 - build an isolated virtualenv with pinned dependencies
# ---------------------------------------------------------------------------
FROM python:3.12.8-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:${PATH}"

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip==24.3.1 \
 && pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
# Stage 2 - minimal runtime image, non-root, read-only-rootfs friendly
# ---------------------------------------------------------------------------
FROM python:3.12.8-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:${PATH}"

# Fixed UID/GID so the pod can satisfy runAsNonRoot: true
RUN groupadd --gid 10001 app \
 && useradd  --uid 10001 --gid 10001 \
             --no-create-home --home-dir /app \
             --shell /usr/sbin/nologin app

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=10001:10001 app ./app

USER 10001:10001

EXPOSE 8000

# Container-level health check (Kubernetes uses its own probes, but this keeps
# `docker run` / Compose / bare Docker deployments honest too).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status==200 else 1)"

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "1", \
     "--no-server-header", \
     "--proxy-headers"]
```
=== FILE: .dockerignore ===
```text
.git
.gitignore
.venv
venv
__pycache__
*.pyc
*.pyo
.pytest_cache
.mypy_cache
.ruff_cache
.env
.env.*
k8s
*.md
Dockerfile
.dockerignore
```
=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: products
  labels:
    name: products
    # Enforce the "restricted" Pod Security Standard so that any pod which
    # forgets a hardening field is rejected at admission time.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```
=== FILE: k8s/secret.yaml ===
```yaml
# ===========================================================================
# TEMPLATE ONLY - this file contains NO real secret material.
# ===========================================================================
# The values below are obvious placeholders.  If applied verbatim the API
# will fail to authenticate against PostgreSQL (fail-closed, never
# fail-open with a default password).
#
# Preferred: create the Secrets out-of-band so nothing sensitive is committed:
#
#   kubectl -n products create secret generic products-api-db \
#     --from-literal=PG_PASSWORD="$(openssl rand -base64 32)"
#
#   kubectl -n products create secret generic postgres-credentials \
#     --from-literal=POSTGRES_USER=postgres \
#     --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)"
#
# In production, manage these with External Secrets Operator, SealedSecrets,
# or the Vault CSI driver so plaintext never lands in Git.
# ===========================================================================
apiVersion: v1
kind: Secret
metadata:
  name: products-api-db
  namespace: products
type: Opaque
stringData:
  PG_PASSWORD: "REPLACE_WITH_STRONG_RANDOM_VALUE"
---
apiVersion: v1
kind: Secret
metadata:
  name: postgres-credentials
  namespace: products
type: Opaque
stringData:
  POSTGRES_USER: "postgres"
  POSTGRES_PASSWORD: "REPLACE_WITH_STRONG_RANDOM_VALUE"
```
=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-api
  namespace: products
  labels:
    app: products-api
spec:
  replicas: 3
  revisionHistoryLimit: 3
  progressDeadlineSeconds: 120
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app: products-api
  template:
    metadata:
      labels:
        app: products-api
    spec:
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
          image: registry.example.com/products-api:1.0.0   # pinned tag, never :latest
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop: ["ALL"]
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: PG_HOST
              value: postgres
            - name: PG_PORT
              value: "5432"
            - name: PG_DB
              value: products
            - name: PG_USER
              value: products_api
            - name: PG_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-api-db
                  key: PG_PASSWORD
            - name: APP_ENV
              value: production
            - name: LOG_LEVEL
              value: INFO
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
            periodSeconds: 5
            timeoutSeconds: 3
            failureThreshold: 12
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        # readOnlyRootFilesystem: true means /tmp must be provided explicitly.
        - name: tmp
          emptyDir: {}
```
=== FILE: k8s/service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: products-api
  namespace: products
  labels:
    app: products-api
spec:
  type: ClusterIP
  selector:
    app: products-api
  ports:
    - name: http
      port: 80
      targetPort: http
      protocol: TCP
```
=== FILE: k8s/networkpolicy.yaml ===
```yaml
# ===========================================================================
# NetworkPolicies are ADDITIVE (union of all matching policies).
# A CNI that enforces NetworkPolicy (Calico, Cilium, Antrea, ...) is required.
# ===========================================================================

# 1) Default-deny everything in the namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: products
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# 2) products-api: ingress ONLY from the authorised gateway pods,
#    egress ONLY to PostgreSQL (5432) and cluster DNS.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: products-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: api-gateway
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
# 3) PostgreSQL: accept connections ONLY from products-api pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: postgres
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: products-api
      ports:
        - protocol: TCP
          port: 5432
  egress:
    # PostgreSQL needs no outbound access beyond DNS.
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
=== FILE: k8s/postgres.yaml ===
```yaml
# Reference PostgreSQL instance for local / dev clusters.
# For production use a managed service or an operator (CloudNativePG, Zalando)
# that handles backups, failover and patching.
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-data
  namespace: products
spec:
  accessModes: ["ReadWriteOnce"]
  resources:
    requests:
      storage: 10Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: products
  labels:
    app: postgres
spec:
  replicas: 1
  strategy:
    type: Recreate
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999        # UID of the "postgres" user in the official image
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-bookworm
          imagePullPolicy: IfNotPresent
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop: ["ALL"]
          env:
            - name: POSTGRES_DB
              value: products
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          ports:
            - name: postgres
              containerPort: 5432
          resources:
            requests:
              cpu: 100m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: tmp
              mountPath: /tmp
            - name: run
              mountPath: /var/run/postgresql
      volumes:
        - name: data
          persistentVolumeClaim:
            claimName: postgres-data
        - name: tmp
          emptyDir: {}
        - name: run
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: products
spec:
  type: ClusterIP
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
      protocol: TCP
```
### Operational Notes & Security Considerations

**Build & run locally**
```bash
docker build -t products-api:1.0.0 .
docker run --rm -p 8000:8000 \
  -e PG_HOST=host.docker.internal -e PG_PORT=5432 \
  -e PG_DB=products -e PG_USER=products_api \
  -e PG_PASSWORD="$(openssl rand -base64 32)" \
  products-api:1.0.0
```

**Deploy to Kubernetes**
```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/secret.yaml          # replace placeholders first!
kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/networkpolicy.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
```

**Security control mapping**

| Control | Where enforced |
|---|---|
| No hardcoded secrets | `k8s/secret.yaml` placeholders + `secretKeyRef` in Deployment; `app/config.py` has no defaults |
| Parameterized SQL only | `app/db.py` + `app/main.py` use `$1, $2, $3` binding exclusively |
| Pinned deps, no known CVEs | `requirements.txt` exact pins; run `pip-audit` in CI |
| Non-root, minimal base, HEALTHCHECK | `Dockerfile` stages, `USER 10001`, `python:3.12-slim`, `HEALTHCHECK` |
| Pod SecurityContext | `k8s/deployment.yaml` — `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, CPU/memory requests+limits |
| Restrictive NetworkPolicy | `k8s/networkpolicy.yaml` — default-deny + explicit allow from `api-gateway` to app, app to postgres:5432, postgres from app only |

**Additional hardening already applied**
- Pod Security Admission `restricted` enforced via namespace labels.
- `automountServiceAccountToken: false` on both workloads.
- `seccompProfile: RuntimeDefault` at pod level.
- Security headers middleware (`nosniff`, `DENY`, `no-referrer`, `no-store`, CSP).
- `/readyz` gates traffic until the database is reachable.
- Docs/OpenAPI disabled when `APP_ENV=production`.
- `readOnlyRootFilesystem` supported by mounting an `emptyDir` at `/tmp`.
- Least-privilege DB role documented in `db/schema.sql` (commented, requires manual bootstrap with the real secret).