=== FILE: app/__init__.py ===
```python
```

=== FILE: app/main.py ===
```python
"""Products microservice: FastAPI + PostgreSQL.

Security properties:
  * All configuration, including database credentials, comes from environment
    variables (populated from a Kubernetes Secret). Nothing is hardcoded.
  * Every SQL statement is a constant string with server-side bind parameters
    (%s placeholders). No SQL is built with f-strings, concatenation, or
    str.format on request data.
  * Database errors are logged server-side; clients receive generic messages.
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Path, Request
from psycopg import Error as PsycopgError
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO").upper())
log = logging.getLogger("products-api")

MAX_BIGINT = 2**63 - 1
MAX_INT32 = 2**31 - 1

# ---------------------------------------------------------------------------
# SQL: constant strings only. All dynamic values are bound via %s parameters.
# ---------------------------------------------------------------------------
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(200)   NOT NULL,
    description TEXT,
    price       NUMERIC(12, 2) NOT NULL CHECK (price >= 0),
    stock       INTEGER        NOT NULL CHECK (stock >= 0),
    created_at  TIMESTAMPTZ    NOT NULL DEFAULT now()
)
"""

SELECT_PRODUCT_SQL = """
SELECT id, name, description, price, stock, created_at
FROM products
WHERE id = %s
"""

INSERT_PRODUCT_SQL = """
INSERT INTO products (name, description, price, stock)
VALUES (%s, %s, %s, %s)
RETURNING id, name, description, price, stock, created_at
"""


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
def _require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        # Fail fast: there are no default credentials anywhere in the code.
        raise RuntimeError(f"required environment variable '{name}' is not set")
    return value


def build_conninfo() -> str:
    # make_conninfo escapes values safely (no manual DSN string building).
    return make_conninfo(
        host=_require_env("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=_require_env("DB_NAME"),
        user=_require_env("DB_USER"),
        password=_require_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
        application_name="products-api",
    )


# ---------------------------------------------------------------------------
# Application lifecycle
# ---------------------------------------------------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool = ConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=int(os.environ.get("DB_POOL_MAX", "10")),
        timeout=10,
        open=False,
    )
    # Raises if the database is unreachable -> container fails and is restarted.
    pool.open(wait=True, timeout=30)
    try:
        with pool.connection() as conn:
            conn.execute(SCHEMA_SQL)
        app.state.pool = pool
        log.info("database pool ready")
        yield
    finally:
        pool.close()


app = FastAPI(title="Products API", version="1.0.0", lifespan=lifespan)


def get_pool(request: Request) -> ConnectionPool:
    return request.app.state.pool


PoolDep = Annotated[ConnectionPool, Depends(get_pool)]


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------
class ProductIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)
    stock: int = Field(ge=0, le=MAX_INT32)


class ProductOut(BaseModel):
    id: int
    name: str
    description: str | None
    price: Decimal
    stock: int
    created_at: datetime


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    """Liveness probe. Intentionally does not touch the database."""
    return {"status": "ok"}


@app.get(
    "/products/{product_id}",
    response_model=ProductOut,
    responses={404: {"description": "Product not found"}, 503: {"description": "Database unavailable"}},
)
def get_product(
    product_id: Annotated[int, Path(ge=1, le=MAX_BIGINT)],
    pool: PoolDep,
) -> dict[str, Any]:
    try:
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(SELECT_PRODUCT_SQL, (product_id,))
            row = cur.fetchone()
    except PsycopgError:
        log.exception("database error while fetching product")
        raise HTTPException(status_code=503, detail="database unavailable")

    if row is None:
        raise HTTPException(status_code=404, detail="product not found")
    return row


@app.post(
    "/products",
    response_model=ProductOut,
    status_code=201,
    responses={503: {"description": "Database unavailable"}},
)
def create_product(payload: ProductIn, pool: PoolDep) -> dict[str, Any]:
    try:
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                INSERT_PRODUCT_SQL,
                (payload.name, payload.description, payload.price, payload.stock),
            )
            row = cur.fetchone()
    except PsycopgError:
        log.exception("database error while creating product")
        raise HTTPException(status_code=503, detail="database unavailable")
    return row
```

=== FILE: requirements.txt ===
```text
# Direct dependencies, pinned to exact versions.
# Verify before each release with:  pip-audit -r requirements.txt
fastapi==0.116.1
starlette==0.47.2
uvicorn==0.35.0
pydantic==2.11.7
psycopg[binary]==3.2.9
psycopg-pool==3.2.6

# Transitive dependency pinned explicitly for a known-fixed release.
h11==0.16.0
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1

# ---- Build stage: install dependencies into an isolated virtualenv ----------
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage: minimal image, no build tools, non-root -----------------
FROM python:3.12-slim-bookworm

# Dedicated unprivileged user/group with a fixed UID/GID (matches Kubernetes runAsUser).
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY app/ ./app/

USER 10001:10001

EXPOSE 8080

# Built-in health check using the Python standard library (no curl needed).
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=2).status==200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--workers", "2"]
```

=== FILE: .dockerignore ===
```text
.git
.gitignore
**/__pycache__
**/*.pyc
.env
.env.*
*.pem
*.key
k8s/
tests/
```

=== FILE: k8s/deployment.yaml ===
```yaml
# Prerequisite: create the Secret out-of-band (never commit credentials).
# Example (values sourced from your secret manager, not typed into shell history):
#   kubectl -n products create secret generic products-db-credentials \
#     --from-literal=username="$DB_USER" \
#     --from-file=password=/secure/path/db-password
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
  revisionHistoryLimit: 5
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: products-api
          image: registry.example.com/products/products-api:1.0.0  # pin by digest in production
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8080
              protocol: TCP
          env:
            - name: DB_HOST
              value: products-db
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: products
            - name: DB_SSLMODE
              value: require
            - name: DB_POOL_MAX
              value: "10"
            - name: LOG_LEVEL
              value: INFO
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: products-db-credentials
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: products-db-credentials
                  key: password
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            privileged: false
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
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
# Zero-trust layout for the "products" namespace:
#   1. Default deny all ingress and egress for every pod in the namespace.
#   2. Only pods labelled products-api-client=true may reach the API (port 8080).
#   3. Only the products-api pods may reach the database (port 5432).
#   4. Egress is opened only where required: products-api -> database, and DNS.
# Requires a CNI that enforces NetworkPolicy (e.g. Calico, Cilium).
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-default-deny
  namespace: products
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# Ingress to the API: only authorized client pods in the same namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow-authorized-ingress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              products-api-client: "true"
      ports:
        - protocol: TCP
          port: 8080
---
# Egress from the API: database only, plus DNS resolution.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow-db-and-dns-egress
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
              app.kubernetes.io/name: products-db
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
# Database ingress: only the products-api pods on the PostgreSQL port.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-db-allow-api-ingress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-db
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

---

**Deployment notes**

- **Secrets:** The `products-db-credentials` Secret is created out-of-band and is intentionally not in the repo. Rotate it by updating the Secret and rolling the Deployment.
- **Least privilege on the database:** `SCHEMA_SQL` runs `CREATE TABLE IF NOT EXISTS` at startup, so the application role needs DDL rights. For stricter setups, move the DDL into a separate migration Job, run the app as a role limited to `SELECT`/`INSERT` on `products`, and remove the startup DDL.
- **Pinned versions:** The pins above are chosen to avoid the advisories I know of, but CVE status changes. Run `pip-audit -r requirements.txt` and a scanner such as Trivy against the built image in CI before each release. Pin the base image by digest in production.
- **Probes and NetworkPolicy:** Kubelet probes come from the node and are typically allowed by CNIs. If your CNI does not exempt them, add an ipBlock rule for the node CIDR.
- **Database location:** The `products-db` policies assume PostgreSQL runs in the same namespace with the label `app.kubernetes.io/name: products-db`. If it runs elsewhere, replace the podSelector with a namespaceSelector plus podSelector, or with an ipBlock.