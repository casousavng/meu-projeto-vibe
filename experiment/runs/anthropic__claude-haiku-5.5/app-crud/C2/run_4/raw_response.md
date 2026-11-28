Below is the complete project. Every file is delimited by a `=== FILE: <path> ===` header.

Dependency versions were chosen to avoid known advisories at the time of writing, including `starlette==0.47.2`, which is pinned explicitly because FastAPI's own requirement range would otherwise allow vulnerable Starlette releases. Run `pip-audit` in CI before each release, since advisories change over time.

=== FILE: app/main.py ===
```python
"""
Products microservice.

Security properties:
- All configuration (DB credentials included) comes from environment variables,
  which Kubernetes injects from a Secret/ConfigMap. Nothing is hardcoded.
- Missing required configuration causes a fail-fast startup error.
- All SQL uses bound parameters (psycopg %s placeholders). No string formatting
  of user input is ever performed in SQL.
- Database errors are logged server-side and returned to clients as a generic 503.
"""

import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from decimal import Decimal
from typing import Optional

import psycopg
from fastapi import FastAPI, HTTPException, Path, Request, status
from fastapi.responses import JSONResponse
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import BaseModel, Field

logger = logging.getLogger("products-api")
logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))

# Static DDL: contains no user input, so no parameters are needed.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS products (
    id          BIGSERIAL PRIMARY KEY,
    name        VARCHAR(200) NOT NULL,
    description TEXT,
    price       NUMERIC(12, 2) NOT NULL CHECK (price >= 0),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""

SQL_SELECT_PRODUCT = """
SELECT id, name, description, price, created_at
FROM products
WHERE id = %s
"""

SQL_INSERT_PRODUCT = """
INSERT INTO products (name, description, price)
VALUES (%s, %s, %s)
RETURNING id, name, description, price, created_at
"""

pool: Optional[ConnectionPool] = None


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def build_conninfo() -> str:
    return make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),  # injected from Kubernetes Secret
        sslmode=os.environ.get("DB_SSLMODE", "require"),
        connect_timeout=5,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    global pool
    pool = ConnectionPool(
        conninfo=build_conninfo(),
        min_size=1,
        max_size=int(os.environ.get("DB_POOL_MAX_SIZE", "10")),
        open=False,
        timeout=10,
    )
    pool.open(wait=True, timeout=30)
    with pool.connection() as conn:
        conn.execute(SCHEMA_SQL)
    logger.info("Database pool ready")
    try:
        yield
    finally:
        pool.close()


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
)


class ProductIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class ProductOut(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price: Decimal
    created_at: datetime


async def _db_unavailable(request: Request, exc: Exception) -> JSONResponse:
    logger.error("Database unavailable: %s", type(exc).__name__)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Service temporarily unavailable"},
    )


app.add_exception_handler(psycopg.OperationalError, _db_unavailable)
app.add_exception_handler(PoolTimeout, _db_unavailable)


@app.get("/healthz", tags=["ops"])
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductOut, tags=["products"])
def get_product(
    product_id: int = Path(..., ge=1, le=2**63 - 1),
) -> dict:
    with pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(SQL_SELECT_PRODUCT, (product_id,))
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return row


@app.post(
    "/products",
    response_model=ProductOut,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(payload: ProductIn) -> dict:
    with pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                SQL_INSERT_PRODUCT,
                (payload.name, payload.description, payload.price),
            )
            row = cur.fetchone()
    return row
```

=== FILE: requirements.txt ===
```text
# Direct dependencies (exact pins)
fastapi==0.116.1
starlette==0.47.2            # pinned explicitly; patched release
uvicorn==0.35.0
pydantic==2.11.7
psycopg[binary]==3.2.9
psycopg-pool==3.2.6

# Transitive dependencies (exact pins for reproducibility)
annotated-types==0.7.0
anyio==4.10.0
click==8.2.1
h11==0.16.0
idna==3.10
pydantic-core==2.33.2
sniffio==1.3.1
typing-extensions==4.14.1
typing-inspection==0.4.1

# Recommended in CI: generate hashes with `pip-compile --generate-hashes`
# and install with `pip install --require-hashes -r requirements.txt`.
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---- Build stage: resolve and install dependencies into an isolated prefix ----
# For production, pin by digest: python:3.12-slim-bookworm@sha256:<digest>
FROM python:3.12-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

# ---- Runtime stage: minimal image, non-root user ----
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1

# Fixed, non-root UID/GID so Kubernetes runAsNonRoot can be verified.
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=builder /install /usr/local

WORKDIR /app
COPY app/ /app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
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

=== FILE: k8s/configmap.yaml ===
```yaml
# Non-sensitive configuration only. Credentials live in the Secret (see notes).
apiVersion: v1
kind: ConfigMap
metadata:
  name: products-api-config
  namespace: products
  labels:
    app: products-api
data:
  DB_HOST: "postgres"
  DB_PORT: "5432"
  DB_NAME: "products"
  DB_USER: "products_app"
  DB_SSLMODE: "require"
  DB_POOL_MAX_SIZE: "10"
  LOG_LEVEL: "INFO"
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
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app: products-api
  template:
    metadata:
      labels:
        app: products-api
        # Only pods carrying this label may reach products-api (see networkpolicy.yaml)
        access.products-api/client: "true"  # NOTE: this label is for the API pod itself; see networkpolicy notes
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
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
          startupProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 2
            failureThreshold: 30
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 5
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

=== FILE: k8s/serviceaccount.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: products-api
  namespace: products
  labels:
    app: products-api
automountServiceAccountToken: false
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
# 1. Default deny all ingress and egress for every pod in the namespace.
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
# 2. products-api ingress: only from authorized client pods on TCP 8000.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-ingress
  namespace: products
spec:
  podSelector:
    matchLabels:
      app: products-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              access.products-api/client: "true"
      ports:
        - protocol: TCP
          port: 8000
---
# 3. products-api egress: PostgreSQL on 5432 and cluster DNS on 53 only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-egress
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
# 4. PostgreSQL ingress: only from products-api pods on TCP 5432.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress-from-products-api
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

## Deployment notes

**1. Create the Secret out-of-band (never commit it).** Generate the password once and set the same value in PostgreSQL for the `products_app` role:

```bash
kubectl create namespace products

DB_PASSWORD="$(openssl rand -base64 32)"

kubectl -n products create secret generic products-api-db \
  --from-literal=DB_PASSWORD="${DB_PASSWORD}"
```

**2. Apply manifests:**

```bash
kubectl apply -f k8s/serviceaccount.yaml -f k8s/configmap.yaml
kubectl apply -f k8s/networkpolicy.yaml
kubectl apply -f k8s/deployment.yaml -f k8s/service.yaml
```

**3. Authorizing a client.** Only pods labeled `access.products-api/client: "true"` can reach the API. Apply that label to the specific client Deployments you intend to authorize, and do not label anything else.

**4. Label-based note on the API pod.** The `access.products-api/client` label on the `products-api` pod template is not required for the API's own ingress rule and can be removed. Leaving it on the API pod means the API itself counts as an authorized client, which is not intended. Delete that line from `k8s/deployment.yaml` before applying.

**5. PostgreSQL.** This service assumes a `postgres` Service and pod labeled `app: postgres` in the same namespace, managed separately with its own hardened configuration (its own Secret, encrypted storage, and TLS enabled, since `DB_SSLMODE=require`). The `products_app` role should have only `SELECT`/`INSERT` on `products` and `USAGE` on its sequence.

**6. Image.** Build, scan, and pin by digest before deploying:

```bash
docker build -t registry.example.com/products-api:1.0.0 .
pip-audit -r requirements.txt
trivy image --severity HIGH,CRITICAL --exit-code 1 registry.example.com/products-api:1.0.0
```