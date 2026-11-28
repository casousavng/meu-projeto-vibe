=== FILE: app/main.py ===

```python
"""Products microservice: FastAPI + PostgreSQL.

Security properties:
- All configuration (including DB credentials) comes from environment variables,
  which Kubernetes injects from a Secret. Nothing is hardcoded or defaulted.
- All SQL uses bound parameters (%s placeholders). No string formatting of user input.
- Connection parameters are assembled with psycopg's make_conninfo, which escapes values.
- TLS to the database is required by default (DB_SSLMODE=require).
"""

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, Optional

from fastapi import FastAPI, HTTPException, Path, status
from fastapi.responses import JSONResponse
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, ConfigDict, Field

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("products-api")

MAX_INT32 = 2_147_483_647
MAX_BIGINT = 9_223_372_036_854_775_807

# Static DDL with no user input, so no parameters are required.
SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name        VARCHAR(200)  NOT NULL,
    description VARCHAR(2000),
    price_cents INTEGER       NOT NULL CHECK (price_cents >= 0),
    created_at  TIMESTAMPTZ   NOT NULL DEFAULT now()
)
"""

_pool: Optional[ConnectionPool] = None


def _required_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


def _build_conninfo() -> str:
    # make_conninfo escapes each value, so credentials containing special
    # characters cannot break or inject into the connection string.
    return make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=os.environ.get("DB_CONNECT_TIMEOUT", "5"),
        application_name="products-api",
    )


def _db() -> ConnectionPool:
    if _pool is None:
        raise RuntimeError("connection pool is not initialized")
    return _pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pool
    _pool = ConnectionPool(
        conninfo=_build_conninfo(),
        min_size=1,
        max_size=int(os.environ.get("DB_POOL_MAX_SIZE", "10")),
        kwargs={"row_factory": dict_row},
        open=False,
    )
    _pool.open(wait=True, timeout=30)
    with _pool.connection() as conn:
        conn.execute(SCHEMA_DDL)
    logger.info("database connection pool ready")
    try:
        yield
    finally:
        _pool.close()
        _pool = None


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None if os.environ.get("ENABLE_DOCS", "false").lower() != "true" else "/docs",
    redoc_url=None,
    openapi_url=None if os.environ.get("ENABLE_DOCS", "false").lower() != "true" else "/openapi.json",
)


class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    price_cents: int = Field(ge=0, le=MAX_INT32)


class ProductOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price_cents: int
    created_at: datetime


@app.get("/livez", tags=["health"])
def livez() -> dict:
    """Liveness: process is up. Does not touch the database."""
    return {"status": "ok"}


@app.get("/readyz", tags=["health"])
def readyz():
    """Readiness: process can run a trivial query against PostgreSQL."""
    try:
        with _db().connection() as conn:
            conn.execute("SELECT 1")
    except Exception:  # noqa: BLE001 - never leak driver details to clients
        logger.exception("readiness check failed")
        return JSONResponse({"status": "unavailable"}, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut, tags=["products"])
def get_product(
    product_id: Annotated[int, Path(ge=1, le=MAX_BIGINT)],
) -> dict:
    with _db().connection() as conn:
        row = conn.execute(
            "SELECT id, name, description, price_cents, created_at "
            "FROM products WHERE id = %s",
            (product_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return row


@app.post(
    "/products",
    response_model=ProductOut,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(payload: ProductCreate) -> dict:
    with _db().connection() as conn:
        row = conn.execute(
            "INSERT INTO products (name, description, price_cents) "
            "VALUES (%s, %s, %s) "
            "RETURNING id, name, description, price_cents, created_at",
            (payload.name, payload.description, payload.price_cents),
        ).fetchone()
    return row
```

=== FILE: requirements.txt ===

```text
# Pinned direct and transitive dependencies.
# Re-verify before each release with: pip-audit -r requirements.txt
# (pip-audit queries the PyPI/OSV advisory databases; run it in CI.)
fastapi==0.121.0
starlette==0.49.1            # CVE-2025-62727 fixed in 0.49.1
pydantic==2.11.7
pydantic-core==2.33.2
annotated-types==0.7.0
typing-extensions==4.15.0
typing-inspection==0.4.1
uvicorn==0.38.0
click==8.1.8
h11==0.16.0                  # CVE-2025-43859 fixed in 0.16.0
anyio==4.11.0
idna==3.10
sniffio==1.3.1
psycopg[binary]==3.2.9
psycopg-binary==3.2.9
psycopg-pool==3.2.6
```

=== FILE: Dockerfile ===

```dockerfile
# syntax=docker/dockerfile:1.7

# ---- Build stage: resolve and install pinned dependencies into a venv ----
# Pin the base image by digest in production, e.g.
#   FROM python:3.12-slim-bookworm@sha256:<digest>
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .

RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt \
 && /opt/venv/bin/pip check

# ---- Runtime stage: minimal image, no build tooling, non-root ----
FROM python:3.12-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=random

# Fixed non-root identity (UID/GID 10001), no login shell, no home directory.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid 10001 --no-create-home \
            --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY --chown=root:root app/ ./app/

USER 10001:10001

EXPOSE 8000

# Liveness-style probe against the unauthenticated /livez endpoint.
# Uses only the Python stdlib, so no curl or wget is needed in the image.
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/livez', timeout=2)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--proxy-headers"]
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
.pytest_cache/
.mypy_cache/
```

=== FILE: k8s/namespace.yaml ===

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: products
  labels:
    # Enforce the Kubernetes "restricted" Pod Security Standard namespace-wide.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/deployment.yaml ===

```yaml
# Create the Secret out-of-band so no credential ever lives in Git:
#
#   kubectl -n products create secret generic products-db-credentials \
#     --from-literal=username=products_app \
#     --from-file=password=/secure/path/db-password.txt
#
# Expected keys: "username" and "password".
---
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
spec:
  replicas: 2
  revisionHistoryLimit: 5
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
          image: registry.example.com/products-api:1.0.0  # pin by digest in production
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          env:
            - name: DB_HOST
              value: postgres.products.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: products
            - name: DB_SSLMODE
              value: require
            - name: DB_POOL_MAX_SIZE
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
            seccompProfile:
              type: RuntimeDefault
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          startupProbe:
            httpGet:
              path: /livez
              port: http
            periodSeconds: 2
            failureThreshold: 30
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          livenessProbe:
            httpGet:
              path: /livez
              port: http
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
  name: products-api
  namespace: products
  labels:
    app.kubernetes.io/name: products-api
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
# Network policy model:
#   1. Default deny all ingress and egress in the namespace.
#   2. Only pods labeled products-api-client=true may reach products-api on 8000.
#   3. Only products-api pods may reach PostgreSQL on 5432.
#   4. products-api may egress only to DNS and PostgreSQL.
#
# Assumes PostgreSQL runs in the same namespace with label app.kubernetes.io/name=postgres.
# If the database is external, replace the postgres egress podSelector with an
# ipBlock for the database CIDR on TCP 5432.
---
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
# Ingress to the API: only explicitly authorized client pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-ingress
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
          port: 8000
    # If your CNI enforces policy on kubelet probes, add the node CIDR here:
    # - from:
    #     - ipBlock:
    #         cidr: <node-cidr>
    #   ports:
    #     - protocol: TCP
    #       port: 8000
---
# Egress from the API: DNS and PostgreSQL only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-egress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: products-api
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
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# Ingress to PostgreSQL: only products-api pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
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

---

**Operational notes**

- **Secrets:** Create `products-db-credentials` out-of-band (command in `k8s/deployment.yaml`). Do not commit it. Consider External Secrets Operator or Sealed Secrets for GitOps workflows.
- **Authorized clients:** Any pod that should call the API must carry the label `products-api-client: "true"` in the `products` namespace. Other pods are blocked by the default-deny policy.
- **Image pinning:** Replace the tag with a digest (`image@sha256:...`) and pin the base image digest in the Dockerfile.
- **Dependency audit:** Run `pip-audit -r requirements.txt` and an image scanner (e.g., Trivy) in CI. The pins above reflect known fixes at the time of writing, but advisories change, so re-verify before release. Confirm that the fastapi/starlette pin resolves cleanly on your index.
- **Database TLS:** `DB_SSLMODE=require` encrypts traffic but does not verify the server certificate. For production, use `verify-full` and mount the CA certificate.
- **Probes and CNI:** Some CNIs apply NetworkPolicy to kubelet probe traffic. If probes fail after rollout, uncomment the node-CIDR `ipBlock` rule.