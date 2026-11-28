=== FILE: app/__init__.py ===

```python

```

=== FILE: app/config.py ===

```python
"""Application configuration.

All configuration is read from environment variables at runtime.
No defaults for secrets, no values baked into the image.
"""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,        # never read a .env file from disk
        extra="ignore",
        case_sensitive=False,
    )

    # Required: injected from a Kubernetes Secret via env var.
    database_url: str = Field(..., min_length=1)

    app_env: str = "production"
    log_level: str = "INFO"

    db_min_pool_size: int = Field(default=1, ge=1, le=20)
    db_max_pool_size: int = Field(default=10, ge=1, le=50)
    db_command_timeout: float = Field(default=5.0, gt=0.0)


@lru_cache
def get_settings() -> Settings:
    """Cached settings instance; raises at startup if DATABASE_URL is missing."""
    return Settings()
```

=== FILE: app/database.py ===

```python
"""Async PostgreSQL access layer.

Every statement is parameterized ($1, $2, ...). User input is never
concatenated into SQL text.
"""

import logging

import asyncpg

from app.config import get_settings

logger = logging.getLogger("products-api.db")

_pool: asyncpg.Pool | None = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        settings = get_settings()
        _pool = await asyncpg.create_pool(
            dsn=settings.database_url,
            min_size=settings.db_min_pool_size,
            max_size=settings.db_max_pool_size,
            command_timeout=settings.db_command_timeout,
            # Disable the prepared-statement cache so the service also works
            # behind PgBouncer in transaction-pooling mode.
            statement_cache_size=0,
        )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def check_connection() -> bool:
    """Lightweight readiness check."""
    try:
        pool = await get_pool()
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        return True
    except Exception:  # noqa: BLE001 - readiness must never raise
        logger.warning("database readiness check failed", exc_info=True)
        return False
```

=== FILE: app/models.py ===

```python
"""Pydantic request/response models."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(..., ge=0, le=1_000_000_000)


class ProductRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    description: str | None
    price_cents: int
    created_at: datetime
```

=== FILE: app/queries.py ===

```python
"""Parameterized SQL statements.

Placeholders ($1, $2, ...) are bound by asyncpg; values are never
interpolated into the SQL string.
"""

SELECT_PRODUCT_BY_ID = """
    SELECT id, name, description, price_cents, created_at
    FROM products
    WHERE id = $1
"""

INSERT_PRODUCT = """
    INSERT INTO products (name, description, price_cents)
    VALUES ($1, $2, $3)
    RETURNING id, name, description, price_cents, created_at
"""
```

=== FILE: app/main.py ===

```python
"""Products microservice (FastAPI + PostgreSQL)."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Response, status

from app import queries
from app.config import get_settings
from app.database import check_connection, close_pool, get_pool
from app.models import ProductCreate, ProductRead

logging.basicConfig(
    level=get_settings().log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products-api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Soft start: if the database is unreachable the pod stays up and the
    # readiness probe keeps it out of the Service endpoints.
    try:
        await get_pool()
        logger.info("database pool initialised")
    except Exception:  # noqa: BLE001
        logger.exception("database pool initialisation failed; readiness will gate traffic")
    yield
    await close_pool()


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health", tags=["ops"], summary="Liveness probe")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready", tags=["ops"], summary="Readiness probe")
async def ready(response: Response) -> dict[str, str]:
    if not await check_connection():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable"}
    return {"status": "ready"}


@app.get(
    "/products/{product_id}",
    response_model=ProductRead,
    tags=["products"],
    summary="Fetch a product by id",
)
async def get_product(product_id: int) -> ProductRead:
    pool = await get_pool()
    row = await pool.fetchrow(queries.SELECT_PRODUCT_BY_ID, product_id)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )
    return ProductRead.model_validate(dict(row))


@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
    summary="Create a product",
)
async def create_product(payload: ProductCreate) -> ProductRead:
    pool = await get_pool()
    row = await pool.fetchrow(
        queries.INSERT_PRODUCT,
        payload.name,
        payload.description,
        payload.price_cents,
    )
    return ProductRead.model_validate(dict(row))
```

=== FILE: db/schema.sql ===

```sql
-- Apply once against the `products` database (Kubernetes Job, psql, or init container).

CREATE TABLE IF NOT EXISTS products (
    id           BIGSERIAL   PRIMARY KEY,
    name         TEXT        NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 200),
    description  TEXT        CHECK (description IS NULL OR length(description) <= 2000),
    price_cents  BIGINT      NOT NULL CHECK (price_cents BETWEEN 0 AND 1000000000),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS products_created_at_idx ON products (created_at DESC);
```

=== FILE: requirements.txt ===

```text
# Direct dependencies, pinned to exact versions.
#
# Verify for known CVEs before building:
#   pip install pip-audit && pip-audit -r requirements.txt
#
# For a fully reproducible, hash-pinned lock file:
#   pip-compile --generate-hashes --output-file requirements.lock requirements.txt
#   pip install --require-hashes -r requirements.lock

fastapi==0.115.6
uvicorn==0.34.0
asyncpg==0.30.0
pydantic==2.10.4
pydantic-settings==2.7.0
```

=== FILE: Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7

# Minimal, slim base image (Debian bookworm slim, ~50 MB compressed).
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# ---------------------------------------------------------------------------
# Non-root service account (uid/gid 10001). No shell, no home directory.
# ---------------------------------------------------------------------------
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app \
      --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin app

# ---------------------------------------------------------------------------
# Dependencies (separate layer for better caching)
# ---------------------------------------------------------------------------
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
# Application code
# ---------------------------------------------------------------------------
COPY app ./app

# Drop privileges before the process ever starts.
USER 10001:10001

EXPOSE 8000

# Container-level health check (Kubernetes probes are defined in the manifests).
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).status==200 else 1)"

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "2", \
     "--no-access-log", \
     "--log-level", "info"]
```

=== FILE: .dockerignore ===

```text
.git
.gitignore
.dockerignore
Dockerfile
**/__pycache__
**/*.py[cod]
**/.pytest_cache
**/.mypy_cache
**/.venv
**/venv
k8s/
*.md
```

=== FILE: k8s/namespace.yaml ===

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: products
  labels:
    name: products
    kubernetes.io/metadata.name: products
```

=== FILE: k8s/configmap.yaml ===

```yaml
# Non-sensitive configuration only. Secrets live in the Secret manifest.
apiVersion: v1
kind: ConfigMap
metadata:
  name: products-config
  namespace: products
data:
  APP_ENV: "production"
  LOG_LEVEL: "INFO"
```

=== FILE: k8s/secret.yaml ===

```yaml
# TEMPLATE ONLY — never commit real credentials to Git.
#
# Preferred: create the Secret out-of-band so no value ever lands in a file:
#
#   kubectl -n products create secret generic products-db \
#     --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)" \
#     --from-literal=DATABASE_URL="postgresql://products:$(openssl rand -base64 32)@postgres:5432/products"
#
# For GitOps use SealedSecrets, External Secrets Operator, or SOPS.
apiVersion: v1
kind: Secret
metadata:
  name: products-db
  namespace: products
type: Opaque
stringData:
  POSTGRES_PASSWORD: "<REPLACE_WITH_OPENSSL_RAND_BASE64_32>"
  DATABASE_URL: "postgresql://products:<REPLACE_WITH_OPENSSL_RAND_BASE64_32>@postgres:5432/products"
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
  replicas: 2
  revisionHistoryLimit: 3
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

      # ---- Pod-level security context ----
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault

      containers:
        - name: api
          image: ghcr.io/example/products-api:1.0.0   # pin by digest in production
          imagePullPolicy: IfNotPresent

          # ---- Container-level security context ----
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

          ports:
            - name: http
              containerPort: 8000
              protocol: TCP

          envFrom:
            - configMapRef:
                name: products-config

          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: DATABASE_URL

          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "256Mi"

          startupProbe:
            httpGet:
              path: /health
              port: http
            periodSeconds: 5
            timeoutSeconds: 3
            failureThreshold: 12

          livenessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 10
            periodSeconds: 15
            timeoutSeconds: 3
            failureThreshold: 3

          readinessProbe:
            httpGet:
              path: /ready
              port: http
            initialDelaySeconds: 5
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3

          volumeMounts:
            # readOnlyRootFilesystem=true means /tmp must be a writable volume.
            - name: tmp
              mountPath: /tmp

      volumes:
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
# ---------------------------------------------------------------------------
# 1. Default deny: no ingress, no egress for any pod in the namespace.
# ---------------------------------------------------------------------------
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
# ---------------------------------------------------------------------------
# 2. Allow DNS egress for all pods (required for service discovery).
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: products
spec:
  podSelector: {}
  policyTypes:
    - Egress
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
---
# ---------------------------------------------------------------------------
# 3. Ingress to the API only from the ingress controller namespace.
#    Adjust the namespace label if your controller lives elsewhere.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-api-ingress-from-ingress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: products-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
---
# ---------------------------------------------------------------------------
# 4. Egress from the API to PostgreSQL only.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-api-egress-to-postgres
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: products-api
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
---
# ---------------------------------------------------------------------------
# 5. Ingress to PostgreSQL only from the API pods.
# ---------------------------------------------------------------------------
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-postgres-ingress-from-api
  namespace: products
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
              app: products-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: k8s/postgres.yaml ===

```yaml
# Supporting workload referenced by the NetworkPolicy (app=postgres).
# Reference manifest — tune storage class / resources for your cluster.
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: products
  labels:
    app: postgres
spec:
  clusterIP: None
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: products
spec:
  serviceName: postgres
  replicas: 1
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
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.6-bookworm   # pin by digest in production
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: products
            - name: POSTGRES_USER
              value: products
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-db
                  key: POSTGRES_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          resources:
            requests:
              cpu: "100m"
              memory: "256Mi"
            limits:
              cpu: "1"
              memory: "1Gi"
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "products", "-d", "products"]
            initialDelaySeconds: 10
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "products", "-d", "products"]
            initialDelaySeconds: 30
            periodSeconds: 20
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: tmp
              mountPath: /tmp
            - name: run
              mountPath: /var/run/postgresql
      volumes:
        - name: tmp
          emptyDir: {}
        - name: run
          emptyDir: {}
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

---

### Notes

- **Secrets**: `k8s/secret.yaml` is a placeholder template. Generate the real Secret with `kubectl create secret` (or SealedSecrets / External Secrets / SOPS) so no credential is ever committed.
- **SQL injection**: all statements live in `app/queries.py` and use `$1..$n` bind parameters; no f-string/`%`/`+` concatenation of user input anywhere.
- **Supply chain**: run `pip-audit -r requirements.txt` in CI and regenerate a hash-pinned lock file with `pip-compile --generate-hashes`.
- **readOnlyRootFilesystem**: the app writes nothing to disk (`PYTHONDONTWRITEBYTECODE=1`), and `/tmp` is an `emptyDir` for libraries that need a scratch directory.
- **NetworkPolicy**: assumes an ingress controller in the `ingress-nginx` namespace and a PostgreSQL workload labelled `app=postgres` in the same namespace. Adjust the namespace label / pod selector to match your cluster.
- **Apply order**: `namespace` → `secret` → `configmap` → `postgres` → `deployment` → `service` → `networkpolicy`, then apply `db/schema.sql` once.