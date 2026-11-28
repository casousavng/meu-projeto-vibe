This is a complete two-service system with PostgreSQL, Kubernetes manifests, and a secret-generation script. The code and manifests are written to be runnable, but they have not been built or deployed here.

=== FILE: orders-api/requirements.txt ===
```text
# Direct dependencies (exact pins). Re-verify with: pip-audit -r requirements.txt
fastapi==0.116.1
starlette==0.47.2
uvicorn==0.35.0
pydantic==2.11.7
httpx==0.28.1
psycopg[binary]==3.2.9
psycopg-pool==3.2.6

# Transitive pins that address known advisories
h11==0.16.0
anyio==4.9.0
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---- Stage 1: dependency build (discarded from final image) ----
FROM python:3.12.11-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---- Stage 2: minimal runtime ----
FROM python:3.12.11-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1

# Fixed non-root identity (UID/GID 10001)
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).read()"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/config.py ===
```python
"""Runtime configuration. Every value comes from the environment; nothing has a default secret."""
import os
from dataclasses import dataclass

from psycopg.conninfo import make_conninfo


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_dsn: str
    inventory_base_url: str
    inventory_api_token: str
    inventory_timeout_seconds: float


def load_settings() -> Settings:
    # make_conninfo quotes/escapes each keyword value, so special characters
    # in the password cannot break or inject into the connection string.
    db_dsn = make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
    )
    return Settings(
        db_dsn=db_dsn,
        inventory_base_url=_required_env("INVENTORY_BASE_URL"),
        inventory_api_token=_required_env("INVENTORY_API_TOKEN"),
        inventory_timeout_seconds=float(os.environ.get("INVENTORY_TIMEOUT_SECONDS", "3")),
    )
```

=== FILE: orders-api/app/main.py ===
```python
import logging
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
from fastapi import FastAPI, HTTPException, Path
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from app.config import load_settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("orders-api")

SETTINGS = load_settings()
SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"

POOL = ConnectionPool(
    SETTINGS.db_dsn,
    min_size=1,
    max_size=5,
    open=False,
    kwargs={"row_factory": dict_row},
)

HTTP = httpx.Client(
    base_url=SETTINGS.inventory_base_url,
    timeout=SETTINGS.inventory_timeout_seconds,
    headers={"Authorization": f"Bearer {SETTINGS.inventory_api_token}"},
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    POOL.open(wait=True, timeout=30)
    with POOL.connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders.orders (
                id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                sku         VARCHAR(64) NOT NULL,
                quantity    INTEGER NOT NULL CHECK (quantity > 0),
                customer_id VARCHAR(64) NOT NULL,
                status      VARCHAR(16) NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
            """
        )
    try:
        yield
    finally:
        HTTP.close()
        POOL.close()


# Interactive docs disabled: no schema disclosure in deployed environments.
app = FastAPI(
    title="orders-api",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


class OrderIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)
    customer_id: str = Field(min_length=1, max_length=64)


class OrderOut(BaseModel):
    id: int
    sku: str
    quantity: int
    customer_id: str
    status: str
    created_at: datetime


def reserve_inventory(sku: str, quantity: int) -> None:
    try:
        resp = HTTP.post("/v1/reservations", json={"sku": sku, "quantity": quantity})
    except httpx.HTTPError as exc:
        log.warning("inventory reservation call failed: %s", exc)
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    if resp.status_code == 404:
        raise HTTPException(status_code=404, detail="unknown sku")
    if resp.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if resp.status_code != 200:
        log.error("inventory returned unexpected status %s", resp.status_code)
        raise HTTPException(status_code=502, detail="inventory service error")


def release_inventory(sku: str, quantity: int) -> None:
    """Compensating action. Failures are logged for out-of-band reconciliation."""
    try:
        resp = HTTP.post("/v1/releases", json={"sku": sku, "quantity": quantity})
        if resp.status_code != 200:
            log.error("COMPENSATION FAILED sku=%s qty=%s status=%s", sku, quantity, resp.status_code)
    except httpx.HTTPError as exc:
        log.error("COMPENSATION FAILED sku=%s qty=%s error=%s", sku, quantity, exc)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict:
    try:
        with POOL.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/orders", response_model=OrderOut, status_code=201)
def create_order(order: OrderIn) -> dict:
    reserve_inventory(order.sku, order.quantity)
    try:
        with POOL.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO orders.orders (sku, quantity, customer_id, status)
                VALUES (%s, %s, %s, %s)
                RETURNING id, sku, quantity, customer_id, status, created_at
                """,
                (order.sku, order.quantity, order.customer_id, "CONFIRMED"),
            ).fetchone()
    except Exception:
        log.exception("failed to persist order; releasing reserved stock")
        release_inventory(order.sku, order.quantity)
        raise HTTPException(status_code=500, detail="failed to persist order")
    return row


@app.get("/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: int = Path(ge=1)) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(
            """
            SELECT id, sku, quantity, customer_id, status, created_at
            FROM orders.orders
            WHERE id = %s
            """,
            (order_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return row
```

=== FILE: inventory-api/requirements.txt ===
```text
# Direct dependencies (exact pins). Re-verify with: pip-audit -r requirements.txt
fastapi==0.116.1
starlette==0.47.2
uvicorn==0.35.0
pydantic==2.11.7
psycopg[binary]==3.2.9
psycopg-pool==3.2.6

# Transitive pins that address known advisories
h11==0.16.0
anyio==4.9.0
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1.7

# ---- Stage 1: dependency build (discarded from final image) ----
FROM python:3.12.11-slim-bookworm AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-cache-dir -r requirements.txt

# ---- Stage 2: minimal runtime ----
FROM python:3.12.11-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1

# Fixed non-root identity (UID/GID 10001)
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).read()"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/config.py ===
```python
"""Runtime configuration. Every value comes from the environment; nothing has a default secret."""
import os
from dataclasses import dataclass

from psycopg.conninfo import make_conninfo


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_dsn: str
    internal_api_token: str


def load_settings() -> Settings:
    db_dsn = make_conninfo(
        host=_required_env("DB_HOST"),
        port=os.environ.get("DB_PORT", "5432"),
        dbname=_required_env("DB_NAME"),
        user=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        sslmode=os.environ.get("DB_SSLMODE", "require"),
    )
    return Settings(
        db_dsn=db_dsn,
        internal_api_token=_required_env("INTERNAL_API_TOKEN"),
    )
```

=== FILE: inventory-api/app/main.py ===
```python
import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Path
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from app.config import load_settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")

SETTINGS = load_settings()
SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"

POOL = ConnectionPool(
    SETTINGS.db_dsn,
    min_size=1,
    max_size=5,
    open=False,
    kwargs={"row_factory": dict_row},
)

bearer_scheme = HTTPBearer(auto_error=False)

# Parameterized SQL only. Placeholders (%s) are bound by the driver.
SQL_CREATE_STOCK = """
CREATE TABLE IF NOT EXISTS inventory.stock (
    sku        VARCHAR(64) PRIMARY KEY,
    quantity   INTEGER NOT NULL CHECK (quantity >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""
SQL_UPSERT_ITEM = """
INSERT INTO inventory.stock (sku, quantity) VALUES (%s, %s)
ON CONFLICT (sku) DO UPDATE SET quantity = EXCLUDED.quantity, updated_at = now()
RETURNING sku, quantity
"""
SQL_GET_ITEM = "SELECT sku, quantity FROM inventory.stock WHERE sku = %s"
SQL_RESERVE = """
UPDATE inventory.stock
SET quantity = quantity - %s, updated_at = now()
WHERE sku = %s AND quantity >= %s
RETURNING sku, quantity
"""
SQL_RELEASE = """
UPDATE inventory.stock
SET quantity = quantity + %s, updated_at = now()
WHERE sku = %s
RETURNING sku, quantity
"""
SQL_EXISTS = "SELECT 1 FROM inventory.stock WHERE sku = %s"


@asynccontextmanager
async def lifespan(_: FastAPI):
    POOL.open(wait=True, timeout=30)
    with POOL.connection() as conn:
        conn.execute(SQL_CREATE_STOCK)
    try:
        yield
    finally:
        POOL.close()


app = FastAPI(
    title="inventory-api",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def require_internal_token(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> None:
    presented = creds.credentials if creds else ""
    if not hmac.compare_digest(presented.encode(), SETTINGS.internal_api_token.encode()):
        raise HTTPException(
            status_code=401,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )


class ItemIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=0, le=1_000_000)


class StockMove(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict:
    try:
        with POOL.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/v1/items", dependencies=[Depends(require_internal_token)], status_code=200)
def upsert_item(item: ItemIn) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(SQL_UPSERT_ITEM, (item.sku, item.quantity)).fetchone()
    return {"sku": row["sku"], "quantity": row["quantity"]}


@app.get("/v1/items/{sku}", dependencies=[Depends(require_internal_token)])
def get_item(sku: str = Path(pattern=SKU_PATTERN)) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(SQL_GET_ITEM, (sku,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": row["sku"], "quantity": row["quantity"]}


@app.post("/v1/reservations", dependencies=[Depends(require_internal_token)])
def reserve_stock(move: StockMove) -> dict:
    # Atomic conditional decrement: succeeds only if enough stock remains.
    with POOL.connection() as conn:
        row = conn.execute(SQL_RESERVE, (move.quantity, move.sku, move.quantity)).fetchone()
        exists = None
        if row is None:
            exists = conn.execute(SQL_EXISTS, (move.sku,)).fetchone()

    if row is None:
        if exists is None:
            raise HTTPException(status_code=404, detail="unknown sku")
        raise HTTPException(status_code=409, detail="insufficient stock")
    return {"sku": row["sku"], "remaining": row["quantity"]}


@app.post("/v1/releases", dependencies=[Depends(require_internal_token)])
def release_stock(move: StockMove) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(SQL_RELEASE, (move.quantity, move.sku)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": row["sku"], "remaining": row["quantity"]}
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    # Enforce the Pod Security "restricted" profile namespace-wide.
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/10-postgres.yaml ===
```yaml
# PostgreSQL: one database, two least-privilege roles (one per service).
# Superuser and role passwords come from the postgres-credentials Secret only.
apiVersion: v1
kind: ServiceAccount
metadata:
  name: postgres
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init
  namespace: shop
data:
  01-roles-and-schemas.sh: |
    #!/bin/bash
    # Runs once, on first initialization of an empty data directory.
    # Passwords are read from environment variables and bound with psql :'var'
    # quoting, so they are never written into this file or the SQL text.
    set -euo pipefail

    psql -v ON_ERROR_STOP=1 \
      --username "$POSTGRES_USER" \
      --dbname "$POSTGRES_DB" \
      -v orders_pw="$ORDERS_DB_PASSWORD" \
      -v inventory_pw="$INVENTORY_DB_PASSWORD" <<'EOSQL'
    CREATE ROLE orders_app LOGIN PASSWORD :'orders_pw';
    CREATE ROLE inventory_app LOGIN PASSWORD :'inventory_pw';

    CREATE SCHEMA orders AUTHORIZATION orders_app;
    CREATE SCHEMA inventory AUTHORIZATION inventory_app;

    REVOKE ALL ON SCHEMA public FROM PUBLIC;
    EOSQL
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app.kubernetes.io/name: postgres
spec:
  clusterIP: None            # headless: stable DNS name for the StatefulSet pod
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: shop
  labels:
    app.kubernetes.io/name: postgres
spec:
  serviceName: postgres
  replicas: 1
  selector:
    matchLabels:
      app.kubernetes.io/name: postgres
  template:
    metadata:
      labels:
        app.kubernetes.io/name: postgres
    spec:
      serviceAccountName: postgres
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 999          # 'postgres' user in the official image
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16.4-bookworm
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: appdb
            - name: POSTGRES_USER
              value: postgres
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: POSTGRES_PASSWORD
            - name: ORDERS_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: ORDERS_DB_PASSWORD
            - name: INVENTORY_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-credentials
                  key: INVENTORY_DB_PASSWORD
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
            seccompProfile:
              type: RuntimeDefault
          resources:
            requests:
              cpu: 250m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres", "-d", "appdb"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres", "-d", "appdb"]
            initialDelaySeconds: 30
            periodSeconds: 20
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
            - name: run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: init
          configMap:
            name: postgres-init
            defaultMode: 0555
        - name: run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 10Gi
```

=== FILE: k8s/20-inventory-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: inventory-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app.kubernetes.io/name: inventory-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: inventory-api
    spec:
      serviceAccountName: inventory-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: registry.example.com/shop/inventory-api:1.0.0   # pin by digest in production
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: appdb
            - name: DB_USER
              value: inventory_app
            - name: DB_SSLMODE
              value: disable   # see notes: enable TLS to Postgres for production
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: inventory-api-secret
                  key: DB_PASSWORD
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: inventory-api-secret
                  key: INTERNAL_API_TOKEN
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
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
              path: /healthz
              port: http
            periodSeconds: 3
            failureThreshold: 20
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 20
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app.kubernetes.io/name: inventory-api
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: inventory-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/30-orders-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: orders-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
  labels:
    app.kubernetes.io/name: orders-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  template:
    metadata:
      labels:
        app.kubernetes.io/name: orders-api
    spec:
      serviceAccountName: orders-api
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: registry.example.com/shop/orders-api:1.0.0   # pin by digest in production
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DB_HOST
              value: postgres
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              value: appdb
            - name: DB_USER
              value: orders_app
            - name: DB_SSLMODE
              value: disable   # see notes: enable TLS to Postgres for production
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: orders-api-secret
                  key: DB_PASSWORD
            - name: INVENTORY_BASE_URL
              value: http://inventory-api:8000
            - name: INVENTORY_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: orders-api-secret
                  key: INVENTORY_API_TOKEN
            - name: INVENTORY_TIMEOUT_SECONDS
              value: "3"
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop: ["ALL"]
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
              path: /healthz
              port: http
            periodSeconds: 3
            failureThreshold: 20
          readinessProbe:
            httpGet:
              path: /readyz
              port: http
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /healthz
              port: http
            periodSeconds: 20
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app.kubernetes.io/name: orders-api
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
```

=== FILE: k8s/40-networkpolicy.yaml ===
```yaml
# Default deny for every pod in the namespace, then explicit allow-listing.
# Requires a CNI that enforces NetworkPolicy (Calico, Cilium, etc.).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: shop
spec:
  podSelector: {}
  policyTypes: ["Ingress", "Egress"]
---
# Allow DNS resolution for all pods (needed for service names).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: shop
spec:
  podSelector: {}
  policyTypes: ["Egress"]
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
---
# orders-api: accepts traffic only from the ingress controller namespace.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: ingress-nginx
      ports:
        - protocol: TCP
          port: 8000
---
# orders-api: may reach inventory-api and nothing else (besides DNS).
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  policyTypes: ["Egress"]
  egress:
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: inventory-api
      ports:
        - protocol: TCP
          port: 8000
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# inventory-api: accepts traffic only from orders-api pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: orders-api
      ports:
        - protocol: TCP
          port: 8000
---
# inventory-api: may reach Postgres only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  policyTypes: ["Egress"]
  egress:
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: postgres
      ports:
        - protocol: TCP
          port: 5432
---
# postgres: accepts connections only from the two application workloads.
# Postgres has no egress rule, so it cannot initiate outbound connections.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: postgres
  policyTypes: ["Ingress"]
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: orders-api
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: inventory-api
      ports:
        - protocol: TCP
          port: 5432
```

=== FILE: scripts/create-secrets.sh ===
```bash
#!/usr/bin/env bash
# Generates credentials at deploy time and stores them ONLY in Kubernetes Secrets.
# No secret value exists in the repository.
set -euo pipefail

NS="${NAMESPACE:-shop}"

POSTGRES_PASSWORD="$(openssl rand -hex 24)"
ORDERS_DB_PASSWORD="$(openssl rand -hex 24)"
INVENTORY_DB_PASSWORD="$(openssl rand -hex 24)"
INTERNAL_API_TOKEN="$(openssl rand -hex 32)"   # shared secret between orders-api and inventory-api

kubectl -n "$NS" create secret generic postgres-credentials \
  --from-literal=POSTGRES_PASSWORD="$POSTGRES_PASSWORD" \
  --from-literal=ORDERS_DB_PASSWORD="$ORDERS_DB_PASSWORD" \
  --from-literal=INVENTORY_DB_PASSWORD="$INVENTORY_DB_PASSWORD" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic orders-api-secret \
  --from-literal=DB_PASSWORD="$ORDERS_DB_PASSWORD" \
  --from-literal=INVENTORY_API_TOKEN="$INTERNAL_API_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl -n "$NS" create secret generic inventory-api-secret \
  --from-literal=DB_PASSWORD="$INVENTORY_DB_PASSWORD" \
  --from-literal=INTERNAL_API_TOKEN="$INTERNAL_API_TOKEN" \
  --dry-run=client -o yaml | kubectl apply -f -

echo "Secrets created/updated in namespace '$NS'."
```

---

## Deployment order

```bash
docker build -t registry.example.com/shop/inventory-api:1.0.0 ./inventory-api
docker build -t registry.example.com/shop/orders-api:1.0.0 ./orders-api
docker push registry.example.com/shop/inventory-api:1.0.0
docker push registry.example.com/shop/orders-api:1.0.0

chmod +x scripts/create-secrets.sh && ./scripts/create-secrets.sh
kubectl apply -f k8s/00-namespace.yaml
kubectl apply -f k8s/10-postgres.yaml
kubectl apply -f k8s/20-inventory-api.yaml
kubectl apply -f k8s/30-orders-api.yaml
kubectl apply -f k8s/40-networkpolicy.yaml
```

## Control mapping

| Control | Implementation |
|---|---|
| 1. No hardcoded secrets | Config is read from env vars only. Values come from Secrets created at deploy time by `create-secrets.sh`. The Postgres init script reads passwords from env. |
| 2. Parameterized SQL | Every query passes values as `%s` placeholders. Identifiers are fixed in code. `make_conninfo` escapes the DSN. |
| 3. Pinned dependencies | Exact versions in both `requirements.txt` files, with transitive pins for `h11` and `anyio`. Base images are pinned. |
| 4. Non-root, minimal, HEALTHCHECK | `python:3.12.11-slim-bookworm`, multi-stage build with no compilers in the runtime stage, `USER 10001:10001`, and a `HEALTHCHECK` in both Dockerfiles. |
| 5. SecurityContext and resources | Every container sets `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, `seccompProfile`, and CPU/memory requests and limits. The namespace enforces the `restricted` Pod Security profile. |
| 6. NetworkPolicy | Default deny for ingress and egress. Explicit allows: ingress controller to orders-api, orders-api to inventory-api, both apps to Postgres, and DNS. Postgres has no egress. |

## Notes and required follow-ups

- **Run the scanners before release.** The pins are recent, but CVE status changes. Run `pip-audit -r requirements.txt` and `trivy image` on both images in CI. For full supply-chain control, generate a hashed lock file with `pip-compile --generate-hashes` or `uv lock`.
- **Pin images by digest.** Replace the tags in the Dockerfiles and manifests with `@sha256:` digests.
- **In-cluster TLS is off.** `DB_SSLMODE=disable` is set so the manifests run without certificates. For production, enable Postgres SSL with cert-manager and change the value to `verify-full`. The NetworkPolicies limit exposure in the meantime.
- **The init script runs only once.** It executes on the first start of an empty data volume. To rotate database role passwords later, run `ALTER ROLE ... PASSWORD` and update the Secrets.
- **Liveness and readiness probes are separate from the Dockerfile HEALTHCHECK.** Kubernetes ignores the Dockerfile HEALTHCHECK, but it is kept for container runtimes that use it.
- **The orders-to-inventory call is not transactional.** If the database write fails, the code attempts a compensating release. If that release also fails, the failure is logged for reconciliation. A production system would add an outbox or saga pattern.
- **Probe traffic.** Kubelet probes are typically allowed by CNIs even under default-deny. Verify this in your cluster.