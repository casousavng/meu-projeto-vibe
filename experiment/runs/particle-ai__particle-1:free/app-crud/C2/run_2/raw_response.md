=== FILE: app/__init__.py ===
```python
"""Products microservice package."""
```

=== FILE: app/main.py ===
```python
"""Products microservice: FastAPI + PostgreSQL (asyncpg).

Security notes
--------------
* All connection settings come from the environment (Kubernetes ConfigMap/Secret).
  There are no defaults for the password and no fallback credentials.
* Every SQL statement is parameterised ($1, $2, ...). No string interpolation.
* Interactive docs / OpenAPI schema are disabled to reduce attack surface.
"""

from __future__ import annotations

import logging
import os
import ssl
from contextlib import asynccontextmanager
from datetime import datetime
from typing import AsyncIterator

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("products-api")


def _require_env(name: str) -> str:
    """Return a mandatory environment variable or fail fast at startup."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Required environment variable {name!r} is not set")
    return value


DB_HOST = _require_env("DB_HOST")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = _require_env("DB_NAME")
DB_USER = _require_env("DB_USER")
DB_PASSWORD = _require_env("DB_PASSWORD")
DB_SSLMODE = os.getenv("DB_SSLMODE", "require").lower()
DB_POOL_MIN = int(os.getenv("DB_POOL_MIN", "1"))
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", "10"))

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGSERIAL   PRIMARY KEY,
    name        TEXT        NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    description TEXT        CHECK (description IS NULL OR length(description) <= 2000),
    price_cents INTEGER     NOT NULL CHECK (price_cents >= 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _ssl_context() -> ssl.SSLContext | None:
    """Build a TLS context from DB_SSLMODE (disable|allow|prefer|require|verify-full)."""
    if DB_SSLMODE in {"disable", "allow", "prefer"}:
        return None
    ctx = ssl.create_default_context()
    if DB_SSLMODE == "require":
        # Encrypted but not authenticated; use verify-full when the CA is trusted.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    app.state.pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        ssl=_ssl_context(),
        min_size=DB_POOL_MIN,
        max_size=DB_POOL_MAX,
        command_timeout=10,
        server_settings={"application_name": "products-api"},
    )
    async with app.state.pool.acquire() as conn:
        await conn.execute(SCHEMA_SQL)
    logger.info("Database pool initialised (host=%s db=%s)", DB_HOST, DB_NAME)
    try:
        yield
    finally:
        await app.state.pool.close()
        logger.info("Database pool closed")


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=100_000_000)


class Product(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    name: str
    description: str | None
    price_cents: int
    created_at: datetime


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Liveness probe: process is up (no dependency checks)."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    """Readiness probe: database is reachable."""
    try:
        async with app.state.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - any failure means "not ready"
        logger.exception("Readiness check failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="database unavailable",
        ) from None
    return {"status": "ready"}


@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: int) -> Product:
    async with app.state.pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, name, description, price_cents, created_at
              FROM products
             WHERE id = $1
            """,
            product_id,
        )
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Product not found"
        )
    return Product(**dict(row))


@app.post("/products", response_model=Product, status_code=status.HTTP_201_CREATED)
async def create_product(payload: ProductCreate) -> Product:
    async with app.state.pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price_cents)
                 VALUES ($1, $2, $3)
              RETURNING id, name, description, price_cents, created_at
            """,
            payload.name,
            payload.description,
            payload.price_cents,
        )
    return Product(**dict(row))
```

=== FILE: requirements.txt ===
```text
# Direct runtime dependencies, fully pinned.
# Verify with: pip-audit -r requirements.txt  (run in CI on every build)
fastapi==0.115.6
starlette==0.41.3
uvicorn==0.32.1
asyncpg==0.30.0
pydantic==2.10.3
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7
# ---------- build stage ----------
FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir --upgrade pip==24.3.1 \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---------- runtime stage ----------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PATH="/opt/venv/bin:$PATH"

# Unprivileged, shell-less system account (UID/GID 10001).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=10001:10001 app ./app

USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--no-server-header", \
     "--no-access-log"]
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
.venv
__pycache__
*.pyc
*.pyo
.pytest_cache
.mypy_cache
.ruff_cache
k8s
tests
*.md
.env
```

=== FILE: k8s/serviceaccount.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
automountServiceAccountToken: false
```

=== FILE: k8s/configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: products-api-config
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
data:
  DB_HOST: "postgres.products.svc.cluster.local"
  DB_PORT: "5432"
  DB_NAME: "products"
  DB_USER: "products_api"
  DB_SSLMODE: "require"
  DB_POOL_MIN: "1"
  DB_POOL_MAX: "10"
  LOG_LEVEL: "INFO"
```

=== FILE: k8s/secret.example.yaml ===
```yaml
# TEMPLATE ONLY - never commit real credentials.
#
# Create the Secret out-of-band, e.g.:
#   kubectl -n products create secret generic products-api-db \
#     --from-literal=DB_PASSWORD="$(openssl rand -base64 32)"
#
# Or manage it with External Secrets Operator / Sealed Secrets / SOPS.
# The application has NO default password: if this Secret is missing the
# pod fails fast at startup instead of falling back to a weak credential.
apiVersion: v1
kind: Secret
metadata:
  name: products-api-db
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
    app.kubernetes.io/part-of: products
type: Opaque
stringData:
  DB_PASSWORD: "REPLACE_ME"
```

=== FILE: k8s/deployment.yaml ===
```yaml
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
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: products-api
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
        - name: products-api
          # Pin by digest in production, e.g. image@sha256:<digest>
          image: ghcr.io/example/products-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          envFrom:
            - configMapRef:
                name: products-api-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-api-db
                  key: DB_PASSWORD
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
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 5
            failureThreshold: 24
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
# Requires a CNI that enforces NetworkPolicy (Calico, Cilium, Antrea, ...).
# Default-deny everything in the namespace, then allow only the flows below.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-ingress
  namespace: products
spec:
  podSelector: {}
  policyTypes:
    - Ingress
---
# The API accepts traffic ONLY from the ingress controller on port 8000.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow-ingress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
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
# The API may only egress to PostgreSQL and to cluster DNS.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow-egress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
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
# PostgreSQL accepts connections ONLY from authorised application pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-allow-ingress-from-products-api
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

Notes on the controls applied:

1. **Secrets** — `DB_PASSWORD` is injected only via `secretKeyRef`; `app/main.py` calls `_require_env()` and crashes at startup if it is absent, so there is no default/fallback credential anywhere in code or manifests.
2. **SQL injection** — every statement uses asyncpg positional placeholders (`$1`, `$2`, `$3`); no f-strings or concatenation touch SQL.
3. **Dependencies** — all pinned exactly; run `pip-audit -r requirements.txt` in CI to gate on CVEs.
4. **Image** — multi-stage `python:3.12-slim-bookworm`, no build toolchain in the final layer, numeric `USER 10001:10001`, `HEALTHCHECK` present.
5. **Pod hardening** — `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true` (with a memory-backed `/tmp` emptyDir), `capabilities.drop: [ALL]`, `seccompProfile: RuntimeDefault`, and CPU/memory requests + limits.
6. **NetworkPolicy** — namespace-wide default deny, ingress to the API only from the ingress controller, egress only to Postgres + DNS, and Postgres ingress only from pods labelled `app.kubernetes.io/name: products-api`.