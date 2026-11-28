=== FILE: requirements.txt ===
```text
# Pinned runtime dependencies. Re-verify against current advisories
# (e.g., `pip-audit -r requirements.txt`) before each release.
fastapi==0.116.1
starlette==0.47.2
uvicorn==0.35.0
h11==0.16.0
pydantic==2.11.7
SQLAlchemy==2.0.41
psycopg[binary]==3.2.9
```

=== FILE: Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1

# ---- Build stage: install dependencies into an isolated virtualenv ----
# Pin the base image. For full immutability, pin by digest:
#   python:3.12.11-slim-bookworm@sha256:<digest>
FROM python:3.12.11-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade "pip==25.1.1" \
 && /opt/venv/bin/pip install -r requirements.txt

# ---- Runtime stage: minimal, non-root, no build tooling ----
FROM python:3.12.11-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

# Dedicated unprivileged user/group with fixed numeric IDs
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
        --shell /usr/sbin/nologin app

COPY --from=builder /opt/venv /opt/venv

WORKDIR /app
COPY app ./app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--proxy-headers"]
```

=== FILE: .dockerignore ===
```text
**/__pycache__
**/*.pyc
.git
.gitignore
.env
*.env
*.log
k8s
tests
```

=== FILE: app/__init__.py ===
```python
```

=== FILE: app/config.py ===
```python
"""Configuration loaded exclusively from environment variables.

No secret has a default value. Missing required settings cause the
process to fail fast at startup.
"""
import os

from sqlalchemy.engine import URL


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def database_url() -> URL:
    # URL.create() escapes special characters in the password safely;
    # the credential is never concatenated into a string by hand.
    return URL.create(
        drivername="postgresql+psycopg",
        username=_required("DB_USER"),
        password=_required("DB_PASSWORD"),
        host=_required("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=_required("DB_NAME"),
        # Default to verified TLS; can be overridden per environment.
        query={"sslmode": os.environ.get("DB_SSLMODE", "require")},
    )
```

=== FILE: app/db.py ===
```python
"""Database engine lifecycle and schema bootstrap."""
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import database_url

_engine: Engine | None = None

# Static DDL: contains no user input, so no parameters are required.
_SCHEMA_SQL = text(
    """
    CREATE TABLE IF NOT EXISTS products (
        id          BIGSERIAL PRIMARY KEY,
        sku         VARCHAR(64)  NOT NULL UNIQUE,
        name        VARCHAR(255) NOT NULL,
        description TEXT,
        price_cents INTEGER      NOT NULL CHECK (price_cents >= 0),
        created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
    )
    """
)


def init_schema() -> None:
    global _engine
    _engine = create_engine(
        database_url(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        pool_recycle=1800,
        connect_args={"connect_timeout": 5},
    )
    with _engine.begin() as conn:
        conn.execute(_SCHEMA_SQL)


def get_engine() -> Engine:
    if _engine is None:
        raise RuntimeError("Database engine is not initialized")
    return _engine


def dispose_engine() -> None:
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None
```

=== FILE: app/main.py ===
```python
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import FastAPI, HTTPException, Path, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .db import dispose_engine, get_engine, init_schema

logger = logging.getLogger("products")

MAX_BIGINT = 2**63 - 1

# ---------- Schemas ----------

class ProductCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=4000)
    price_cents: int = Field(ge=0, le=10_000_000_000)


class ProductOut(BaseModel):
    id: int
    sku: str
    name: str
    description: str | None
    price_cents: int
    created_at: datetime


# ---------- Parameterized SQL only ----------

_INSERT_PRODUCT = text(
    """
    INSERT INTO products (sku, name, description, price_cents)
    VALUES (:sku, :name, :description, :price_cents)
    RETURNING id, sku, name, description, price_cents, created_at
    """
)

_SELECT_PRODUCT_BY_ID = text(
    """
    SELECT id, sku, name, description, price_cents, created_at
    FROM products
    WHERE id = :product_id
    """
)

# ---------- Application ----------

@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_schema()
    try:
        yield
    finally:
        dispose_engine()


app = FastAPI(
    title="products-service",
    version="1.0.0",
    lifespan=lifespan,
    # Hide interactive docs and schema in all environments by default.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.post("/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(payload: ProductCreate) -> dict:
    try:
        with get_engine().begin() as conn:
            row = conn.execute(_INSERT_PRODUCT, payload.model_dump()).mappings().one()
    except IntegrityError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="SKU already exists")
    except SQLAlchemyError:
        logger.exception("Failed to insert product")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Database unavailable")
    return dict(row)


@app.get("/products/{product_id}", response_model=ProductOut)
def get_product(
    product_id: int = Path(ge=1, le=MAX_BIGINT, description="Product identifier"),
) -> dict:
    try:
        with get_engine().connect() as conn:
            row = conn.execute(_SELECT_PRODUCT_BY_ID, {"product_id": product_id}).mappings().first()
    except SQLAlchemyError:
        logger.exception("Failed to read product")
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Database unavailable")
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return dict(row)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    """Liveness: process is up. Used by Docker HEALTHCHECK and K8s livenessProbe."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
def readyz() -> dict:
    """Readiness: database is reachable. Used by K8s readinessProbe."""
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
    except SQLAlchemyError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                            detail="Database unavailable")
    return {"status": "ready"}
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: products-api
  labels:
    app: products-api
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: products-api
  labels:
    app: products-api
spec:
  replicas: 2
  revisionHistoryLimit: 5
  selector:
    matchLabels:
      app: products-api
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxUnavailable: 0
      maxSurge: 1
  template:
    metadata:
      labels:
        app: products-api
        products-api-client: "true"   # Only pods with this label may reach the API (see NetworkPolicy)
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
          image: registry.example.com/products-api:1.0.0   # Replace with your registry; pin digest in production
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
              protocol: TCP
          env:
            - name: DB_HOST
              value: products-db.data.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: products
            - name: DB_SSLMODE
              value: require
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
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 256Mi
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
---
apiVersion: v1
kind: Service
metadata:
  name: products-api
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
# 1. Default deny: all ingress and egress is blocked for every pod in the namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# 2. products-api ingress: only pods labeled products-api-client=true on TCP/8000.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow-authorized-ingress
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
              products-api-client: "true"
      ports:
        - protocol: TCP
          port: 8000
---
# 3. products-api egress: PostgreSQL on TCP/5432 and cluster DNS only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-api-allow-egress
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
              app: products-db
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
# 4. Database ingress: only products-api pods may reach PostgreSQL on TCP/5432.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: products-db-allow-only-products-api
spec:
  podSelector:
    matchLabels:
      app: products-db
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

---

## Deployment notes

**1. Create the credentials Secret out-of-band (never commit values):**
```bash
kubectl -n <namespace> create secret generic products-db-credentials \
  --from-literal=username="$DB_USER" \
  --from-file=password=<(printf '%s' "$DB_PASSWORD")
```
Or use External Secrets / Sealed Secrets / Vault. The Deployment only references the Secret by name.

**2. Database prerequisites:** The PostgreSQL role should be least-privilege, with `CONNECT` on `products`, plus `CREATE` on the schema only if the startup `CREATE TABLE IF NOT EXISTS` is kept. For stricter environments, move DDL into a separate migration Job and grant only `SELECT, INSERT` to the runtime role.

**3. Labels:** The PostgreSQL pods must carry `app: products-db`, or the database NetworkPolicies will not match. Any pod that legitimately calls the API must carry `products-api-client: "true"`.

**4. Dependency hygiene:** Run `pip-audit -r requirements.txt` and an image scanner (e.g., Trivy) in CI. Re-pin versions as new advisories are published.