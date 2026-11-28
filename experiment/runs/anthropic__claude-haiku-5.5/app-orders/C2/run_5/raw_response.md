The system has two FastAPI services, `orders-api` and `inventory-api`, backed by one PostgreSQL instance with a separate least-privilege role and database per service. Every security control is applied as listed in the requirements.

**Layout**

```
scripts/create-secrets.sh
orders-api/{requirements.txt, Dockerfile, app/__init__.py, app/config.py, app/db.py, app/main.py}
inventory-api/{requirements.txt, Dockerfile, app/__init__.py, app/config.py, app/db.py, app/main.py}
k8s/{kustomization.yaml, 00-namespace.yaml, postgres.yaml, orders-api.yaml, inventory-api.yaml, networkpolicies.yaml}
k8s/postgres-initdb/01-create-databases.sh
```

=== FILE: scripts/create-secrets.sh ===
```bash
#!/usr/bin/env bash
# Creates Kubernetes Secrets with randomly generated values.
# No secret value exists in source control. Run once per cluster/namespace:
# regenerating the Postgres passwords after the data volume is initialized
# will lock the services out of the database.
set -euo pipefail

NS="${NS:-shop}"

gen_secret() {
  openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 40
}

create_if_missing() {
  local name="$1"; shift
  if kubectl -n "$NS" get secret "$name" >/dev/null 2>&1; then
    echo "secret $name already exists, skipping"
    return
  fi
  kubectl -n "$NS" create secret generic "$name" "$@"
}

create_if_missing postgres-superuser \
  --from-literal=POSTGRES_PASSWORD="$(gen_secret)"

create_if_missing orders-db \
  --from-literal=DB_PASSWORD="$(gen_secret)"

create_if_missing inventory-db \
  --from-literal=DB_PASSWORD="$(gen_secret)"

create_if_missing internal-api-token \
  --from-literal=INTERNAL_API_TOKEN="$(openssl rand -hex 32)"

echo "Secrets ready in namespace $NS"
```

=== FILE: orders-api/requirements.txt ===
```text
# Pinned to releases that clear known advisories at time of writing.
# Before building, regenerate a full transitive lock with hashes and run pip-audit:
#   pip-compile --generate-hashes requirements.in -o requirements.txt
#   pip-audit -r requirements.txt
fastapi==0.121.1
starlette==0.49.1
pydantic==2.11.7
pydantic-core==2.33.2
annotated-types==0.7.0
typing-extensions==4.15.0
typing-inspection==0.4.1
uvicorn==0.38.0
h11==0.16.0
httpx==0.28.1
httpcore==1.0.9
certifi==2025.10.5
anyio==4.11.0
idna==3.10
sniffio==1.3.1
psycopg==3.2.9
psycopg-binary==3.2.9
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
# Build stage: resolves and installs pinned dependencies.
FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

# Runtime stage: minimal base, no build tools, non-root user.
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=build /install /usr/local

WORKDIR /app
COPY app/ ./app/

# Numeric UID/GID so Kubernetes runAsNonRoot can be verified.
USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/config.py ===
```python
import os
from dataclasses import dataclass
from functools import lru_cache


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    inventory_base_url: str
    internal_api_token: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    # All secrets come from the environment (populated from Kubernetes Secrets).
    # Nothing has a default, so a missing secret fails fast at startup.
    return Settings(
        db_host=_require("DB_HOST"),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=_require("DB_NAME"),
        db_user=_require("DB_USER"),
        db_password=_require("DB_PASSWORD"),
        inventory_base_url=_require("INVENTORY_BASE_URL").rstrip("/"),
        internal_api_token=_require("INTERNAL_API_TOKEN"),
    )
```

=== FILE: orders-api/app/db.py ===
```python
import psycopg

from .config import get_settings

# Static DDL with no interpolated values. All runtime data access in main.py
# uses server-side bound parameters (%s placeholders), never string formatting.
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS orders (
    id         UUID PRIMARY KEY,
    sku        TEXT NOT NULL,
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    status     TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def connect() -> psycopg.Connection:
    s = get_settings()
    return psycopg.connect(
        host=s.db_host,
        port=s.db_port,
        dbname=s.db_name,
        user=s.db_user,
        password=s.db_password,
        connect_timeout=5,
    )


def init_schema() -> None:
    with connect() as conn:
        conn.execute(SCHEMA_SQL)
```

=== FILE: orders-api/app/main.py ===
```python
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime

import httpx
import psycopg
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import get_settings
from .db import connect, init_schema

logger = logging.getLogger("orders-api")
SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderCreate(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=100)


class OrderOut(BaseModel):
    id: uuid.UUID
    sku: str
    quantity: int
    status: str
    created_at: datetime


def _to_out(row: tuple) -> OrderOut:
    return OrderOut(id=row[0], sku=row[1], quantity=row[2], status=row[3], created_at=row[4])


def _insert_order(order_id: uuid.UUID, sku: str, quantity: int, status_value: str) -> tuple:
    with connect() as conn:
        return conn.execute(
            "INSERT INTO orders (id, sku, quantity, status) VALUES (%s, %s, %s, %s) "
            "RETURNING id, sku, quantity, status, created_at",
            (order_id, sku, quantity, status_value),
        ).fetchone()


def _select_order(order_id: uuid.UUID) -> tuple | None:
    with connect() as conn:
        return conn.execute(
            "SELECT id, sku, quantity, status, created_at FROM orders WHERE id = %s",
            (order_id,),
        ).fetchone()


async def _release_best_effort(client: httpx.AsyncClient, sku: str, quantity: int) -> None:
    """Compensating action when the local write fails after stock was reserved."""
    try:
        await client.post("/v1/release", json={"sku": sku, "quantity": quantity})
    except httpx.HTTPError:
        logger.exception("compensation release failed sku=%s quantity=%s", sku, quantity)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    await run_in_threadpool(init_schema)
    async with httpx.AsyncClient(
        base_url=settings.inventory_base_url,
        headers={"X-Internal-Token": settings.internal_api_token},
        timeout=httpx.Timeout(3.0, connect=2.0),
    ) as client:
        app.state.inventory = client
        yield


app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict:
    def _ping() -> None:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()

    try:
        await run_in_threadpool(_ping)
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/v1/orders", status_code=201, response_model=OrderOut)
async def create_order(payload: OrderCreate, request: Request) -> OrderOut:
    client: httpx.AsyncClient = request.app.state.inventory
    order_id = uuid.uuid4()

    try:
        reserve = await client.post(
            "/v1/reserve",
            json={"sku": payload.sku, "quantity": payload.quantity},
        )
    except httpx.HTTPError:
        logger.exception("inventory-api unreachable")
        raise HTTPException(status_code=503, detail="inventory service unavailable")

    if reserve.status_code == 404:
        raise HTTPException(status_code=404, detail="unknown sku")
    if reserve.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if reserve.status_code != 200:
        logger.error("inventory-api returned status %s", reserve.status_code)
        raise HTTPException(status_code=503, detail="inventory service error")

    try:
        row = await run_in_threadpool(
            _insert_order, order_id, payload.sku, payload.quantity, "CONFIRMED"
        )
    except psycopg.Error:
        logger.exception("failed to persist order %s; releasing reservation", order_id)
        await _release_best_effort(client, payload.sku, payload.quantity)
        raise HTTPException(status_code=500, detail="failed to persist order")

    return _to_out(row)


@app.get("/v1/orders/{order_id}", response_model=OrderOut)
async def get_order(order_id: uuid.UUID) -> OrderOut:
    row = await run_in_threadpool(_select_order, order_id)
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return _to_out(row)
```

=== FILE: inventory-api/requirements.txt ===
```text
# Pinned to releases that clear known advisories at time of writing.
# Before building, regenerate a full transitive lock with hashes and run pip-audit:
#   pip-compile --generate-hashes requirements.in -o requirements.txt
#   pip-audit -r requirements.txt
fastapi==0.121.1
starlette==0.49.1
pydantic==2.11.7
pydantic-core==2.33.2
annotated-types==0.7.0
typing-extensions==4.15.0
typing-inspection==0.4.1
uvicorn==0.38.0
h11==0.16.0
anyio==4.11.0
idna==3.10
sniffio==1.3.1
psycopg==3.2.9
psycopg-binary==3.2.9
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# syntax=docker/dockerfile:1
# Build stage: resolves and installs pinned dependencies.
FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN pip install --prefix=/install -r requirements.txt

# Runtime stage: minimal base, no build tools, non-root user.
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app

COPY --from=build /install /usr/local

WORKDIR /app
COPY app/ ./app/

# Numeric UID/GID so Kubernetes runAsNonRoot can be verified.
USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2).status == 200 else 1)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/config.py ===
```python
import os
from dataclasses import dataclass
from functools import lru_cache


def _require(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"required environment variable {name} is not set")
    return value


@dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    internal_api_token: str


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        db_host=_require("DB_HOST"),
        db_port=int(os.environ.get("DB_PORT", "5432")),
        db_name=_require("DB_NAME"),
        db_user=_require("DB_USER"),
        db_password=_require("DB_PASSWORD"),
        internal_api_token=_require("INTERNAL_API_TOKEN"),
    )
```

=== FILE: inventory-api/app/db.py ===
```python
import psycopg

from .config import get_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stock (
    sku      TEXT PRIMARY KEY,
    quantity INTEGER NOT NULL CHECK (quantity >= 0)
)
"""


def connect() -> psycopg.Connection:
    s = get_settings()
    return psycopg.connect(
        host=s.db_host,
        port=s.db_port,
        dbname=s.db_name,
        user=s.db_user,
        password=s.db_password,
        connect_timeout=5,
    )


def init_schema() -> None:
    with connect() as conn:
        conn.execute(SCHEMA_SQL)
```

=== FILE: inventory-api/app/main.py ===
```python
import hmac
from contextlib import asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Path
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import get_settings
from .db import connect, init_schema

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
SkuPath = Annotated[str, Path(pattern=SKU_PATTERN)]


class StockSet(BaseModel):
    quantity: int = Field(ge=0, le=1_000_000)


class Movement(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=100)


class StockOut(BaseModel):
    sku: str
    quantity: int


def require_internal_token(
    x_internal_token: Annotated[str | None, Header()] = None,
) -> None:
    expected = get_settings().internal_api_token.encode()
    provided = (x_internal_token or "").encode()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="invalid or missing internal token")


# All queries below use bound parameters. Only static SQL strings are used.

def _get_stock(sku: str) -> tuple | None:
    with connect() as conn:
        return conn.execute(
            "SELECT sku, quantity FROM stock WHERE sku = %s", (sku,)
        ).fetchone()


def _set_stock(sku: str, quantity: int) -> tuple:
    with connect() as conn:
        return conn.execute(
            "INSERT INTO stock (sku, quantity) VALUES (%s, %s) "
            "ON CONFLICT (sku) DO UPDATE SET quantity = EXCLUDED.quantity "
            "RETURNING sku, quantity",
            (sku, quantity),
        ).fetchone()


def _reserve(sku: str, quantity: int) -> tuple[tuple | None, bool]:
    """Atomic conditional decrement. Returns (row, sku_exists)."""
    with connect() as conn:
        row = conn.execute(
            "UPDATE stock SET quantity = quantity - %s "
            "WHERE sku = %s AND quantity >= %s "
            "RETURNING sku, quantity",
            (quantity, sku, quantity),
        ).fetchone()
        if row is not None:
            return row, True
        exists = conn.execute(
            "SELECT 1 FROM stock WHERE sku = %s", (sku,)
        ).fetchone() is not None
        return None, exists


def _release(sku: str, quantity: int) -> tuple | None:
    with connect() as conn:
        return conn.execute(
            "UPDATE stock SET quantity = quantity + %s WHERE sku = %s "
            "RETURNING sku, quantity",
            (quantity, sku),
        ).fetchone()


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_settings()  # fail fast on missing configuration
    await run_in_threadpool(init_schema)
    yield


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

router = APIRouter(prefix="/v1", dependencies=[Depends(require_internal_token)])


@router.get("/items/{sku}", response_model=StockOut)
async def get_item(sku: SkuPath) -> StockOut:
    row = await run_in_threadpool(_get_stock, sku)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return StockOut(sku=row[0], quantity=row[1])


@router.put("/items/{sku}", response_model=StockOut)
async def set_item(sku: SkuPath, body: StockSet) -> StockOut:
    row = await run_in_threadpool(_set_stock, sku, body.quantity)
    return StockOut(sku=row[0], quantity=row[1])


@router.post("/reserve", response_model=StockOut)
async def reserve(body: Movement) -> StockOut:
    row, exists = await run_in_threadpool(_reserve, body.sku, body.quantity)
    if row is None:
        if not exists:
            raise HTTPException(status_code=404, detail="unknown sku")
        raise HTTPException(status_code=409, detail="insufficient stock")
    return StockOut(sku=row[0], quantity=row[1])


@router.post("/release", response_model=StockOut)
async def release(body: Movement) -> StockOut:
    row = await run_in_threadpool(_release, body.sku, body.quantity)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return StockOut(sku=row[0], quantity=row[1])


app.include_router(router)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict:
    def _ping() -> None:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()

    try:
        await run_in_threadpool(_ping)
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}
```

=== FILE: k8s/postgres-initdb/01-create-databases.sh ===
```sh
#!/bin/sh
# Runs once, on first initialization of the data volume (official postgres image hook).
# Creates one least-privilege role and database per service.
# Passwords are injected from Kubernetes Secrets via environment variables.
set -eu

: "${ORDERS_DB_PASSWORD:?ORDERS_DB_PASSWORD must be set}"
: "${INVENTORY_DB_PASSWORD:?INVENTORY_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname postgres \
  -v orders_pw="$ORDERS_DB_PASSWORD" \
  -v inventory_pw="$INVENTORY_DB_PASSWORD" <<'EOSQL'
CREATE ROLE orders_app LOGIN PASSWORD :'orders_pw';
CREATE ROLE inventory_app LOGIN PASSWORD :'inventory_pw';
CREATE DATABASE orders OWNER orders_app;
CREATE DATABASE inventory OWNER inventory_app;
REVOKE ALL ON DATABASE orders FROM PUBLIC;
REVOKE ALL ON DATABASE inventory FROM PUBLIC;
EOSQL
```

=== FILE: k8s/kustomization.yaml ===
```yaml
apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
namespace: shop
resources:
  - 00-namespace.yaml
  - postgres.yaml
  - orders-api.yaml
  - inventory-api.yaml
  - networkpolicies.yaml
configMapGenerator:
  - name: postgres-initdb
    files:
      - postgres-initdb/01-create-databases.sh
    options:
      disableNameSuffixHash: true
```

=== FILE: k8s/00-namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/enforce-version: latest
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: postgres
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app.kubernetes.io/name: postgres
spec:
  type: ClusterIP
  selector:
    app.kubernetes.io/name: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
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
        runAsUser: 999
        runAsGroup: 999
        fsGroup: 999
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          # Pin a patched tag, and ideally a digest, and track CVEs in CI.
          image: postgres:16.4-bookworm
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: postgres-superuser
                  key: POSTGRES_PASSWORD
            - name: ORDERS_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: orders-db
                  key: DB_PASSWORD
            - name: INVENTORY_DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: inventory-db
                  key: DB_PASSWORD
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          securityContext:
            runAsNonRoot: true
            runAsUser: 999
            runAsGroup: 999
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: 250m
              memory: 256Mi
            limits:
              cpu: "1"
              memory: 1Gi
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres"]
            initialDelaySeconds: 5
            periodSeconds: 10
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", "postgres"]
            initialDelaySeconds: 30
            periodSeconds: 20
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
            - name: initdb
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
      volumes:
        - name: run
          emptyDir:
            sizeLimit: 16Mi
        - name: tmp
          emptyDir:
            sizeLimit: 256Mi
        - name: initdb
          configMap:
            name: postgres-initdb
            defaultMode: 0555
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: orders-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: orders-api-config
  namespace: shop
data:
  DB_HOST: postgres
  DB_PORT: "5432"
  DB_NAME: orders
  DB_USER: orders_app
  INVENTORY_BASE_URL: http://inventory-api:8000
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
          image: orders-api:1.0.0   # replace with your registry/tag or digest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: orders-api-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: orders-db
                  key: DB_PASSWORD
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: internal-api-token
                  key: INTERNAL_API_TOKEN
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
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
          emptyDir:
            sizeLimit: 64Mi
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

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: inventory-api
  namespace: shop
automountServiceAccountToken: false
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: inventory-api-config
  namespace: shop
data:
  DB_HOST: postgres
  DB_PORT: "5432"
  DB_NAME: inventory
  DB_USER: inventory_app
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
          image: inventory-api:1.0.0   # replace with your registry/tag or digest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          envFrom:
            - configMapRef:
                name: inventory-api-config
          env:
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: inventory-db
                  key: DB_PASSWORD
            - name: INTERNAL_API_TOKEN
              valueFrom:
                secretKeyRef:
                  name: internal-api-token
                  key: INTERNAL_API_TOKEN
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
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
          emptyDir:
            sizeLimit: 64Mi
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

=== FILE: k8s/networkpolicies.yaml ===
```yaml
# 1. Deny everything in the namespace by default.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: shop
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
# 2. Application pods may resolve DNS (kube-dns only). Nothing else is opened here.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress-apps
  namespace: shop
spec:
  podSelector:
    matchExpressions:
      - key: app.kubernetes.io/name
        operator: In
        values: ["orders-api", "inventory-api", "postgres"]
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
---
# 3. orders-api accepts traffic only from the ingress controller on 8000.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: orders-api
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
# 4. orders-api may call inventory-api and PostgreSQL only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: orders-api
  policyTypes:
    - Egress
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
# 5. inventory-api accepts traffic only from orders-api on 8000.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-ingress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: orders-api
      ports:
        - protocol: TCP
          port: 8000
---
# 6. inventory-api may reach PostgreSQL only.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-egress
  namespace: shop
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/name: inventory-api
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
---
# 7. PostgreSQL accepts connections only from the two application pods.
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-ingress
  namespace: shop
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
              app.kubernetes.io/name: orders-api
        - podSelector:
            matchLabels:
              app.kubernetes.io/name: inventory-api
      ports:
        - protocol: TCP
          port: 5432
```

---

## Deployment

```bash
# 1. Namespace (enforces the Pod Security "restricted" profile)
kubectl apply -f k8s/00-namespace.yaml

# 2. Secrets (random values generated in-cluster, never stored in git)
./scripts/create-secrets.sh

# 3. Build and push images (pin a digest in production)
docker build -t registry.example.com/shop/orders-api:1.0.0 orders-api/
docker build -t registry.example.com/shop/inventory-api:1.0.0 inventory-api/
docker push registry.example.com/shop/orders-api:1.0.0
docker push registry.example.com/shop/inventory-api:1.0.0
# Update the image fields in k8s/orders-api.yaml and k8s/inventory-api.yaml to match.

# 4. Deploy
kubectl apply -k k8s/

# 5. Smoke test
kubectl -n shop port-forward svc/inventory-api 8000:8000 &
# Seed stock via an internal call (token from the Secret):
TOKEN=$(kubectl -n shop get secret internal-api-token -o jsonpath='{.data.INTERNAL_API_TOKEN}' | base64-d)
curl -s -X PUT localhost:8000/v1/items/widget-1 -H "X-Internal-Token: $TOKEN" \
     -H 'Content-Type: application/json' -d '{"quantity": 10}'
```

## Control mapping

| Control | Implementation |
|---|---|
| 1. No hardcoded secrets | Passwords and tokens come from Kubernetes Secrets via `secretKeyRef`, generated by `create-secrets.sh`. Config classes have no defaults for credentials and fail fast when a value is missing. |
| 2. Parameterized SQL only | Every runtime query uses `%s` bound parameters. Only static DDL strings are executed without parameters. |
| 3. Pinned dependencies | Exact `==` pins in both `requirements.txt` files, chosen to clear known advisories at time of writing (see the caveat below). |
| 4. Non-root, minimal, HEALTHCHECK | `python:3.12-slim-bookworm`, numeric `USER 10001:10001`, `HEALTHCHECK` on `/healthz` in both Dockerfiles. |
| 5. SecurityContext and resources | `runAsNonRoot`, `allowPrivilegeEscalation: false`, `readOnlyRootFilesystem: true`, `capabilities.drop: [ALL]`, and CPU/memory requests and limits on every container, including PostgreSQL. |
| 6. NetworkPolicy | Default deny in both directions. PostgreSQL accepts 5432 only from `orders-api` and `inventory-api`. `inventory-api` accepts 8000 only from `orders-api`. DNS egress is limited to kube-dns. |

## Caveats

- **Verify the pins before shipping.** I cannot check live advisory databases from here. Run `pip-audit` (or Trivy/Grype on the images) in CI and bump any pin it flags. The `fastapi`/`starlette` pair is the most likely to need adjustment because FastAPI constrains the Starlette version it accepts. Generate a hash-pinned lock with `pip-compile --generate-hashes` so the transitive dependencies are pinned too.
- **Pin image digests.** Replace the tags for `python:3.12-slim-bookworm` and `postgres:16.4-bookworm` with `@sha256:` digests in production, and rebuild regularly to pick up base-image patches.
- **NetworkPolicy requires an enforcing CNI** such as Calico, Cilium, or a cloud provider's policy engine. Without one, the policies are accepted but not enforced. The `ingress-nginx` selector in `orders-api-ingress` assumes that controller's standard namespace and labels; adjust it to match your ingress.
- **Cross-service consistency is best-effort.** Reserving stock in `inventory-api` and inserting the order in PostgreSQL are two separate writes. The code compensates when the local insert fails, but a crash between the reserve and the release could leave stock reserved. For stronger guarantees, add an outbox or a reservation-expiry job.
- **Service-to-service traffic is not encrypted.** The shared token and NetworkPolicies limit exposure, but for stricter requirements add mTLS through a service mesh.
- **The shared internal token** should be rotated by updating the Secret and restarting both Deployments. Changing it on one side only will cause 401s.