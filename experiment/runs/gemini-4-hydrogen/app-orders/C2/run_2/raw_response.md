=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.8
starlette==0.45.3
uvicorn==0.34.0
pydantic==2.10.6
pydantic-core==2.27.2
asyncpg==0.30.0
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/db.py ===
```python
import os
import asyncpg


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = require_env("DB_HOST")
    port = int(require_env("DB_PORT"))
    database = require_env("DB_NAME")
    user = require_env("DB_USER")
    password = require_env("DB_PASSWORD")

    pool = await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        min_size=2,
        max_size=10,
        command_timeout=5.0,
    )

    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory_items (
                sku VARCHAR(64) PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity >= 0),
                unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )

    return pool
```

=== FILE: inventory-api/app/models.py ===
```python
from datetime import datetime
from pydantic import BaseModel, Field


SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class ItemUpsertRequest(BaseModel):
    sku: str = Field(..., pattern=SKU_PATTERN)
    name: str = Field(..., min_length=1, max_length=255)
    quantity: int = Field(..., ge=0)
    unit_price_cents: int = Field(..., ge=0)


class StockAdjustmentRequest(BaseModel):
    quantity: int = Field(..., gt=0)


class ItemResponse(BaseModel):
    sku: str
    name: str
    quantity: int
    unit_price_cents: int
    updated_at: datetime
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
from fastapi import FastAPI, HTTPException, Path, Request, status

from app.db import create_db_pool
from app.models import (
    ItemResponse,
    ItemUpsertRequest,
    SKU_PATTERN,
    StockAdjustmentRequest,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db_pool = await create_db_pool()
    try:
        yield
    finally:
        await app.state.db_pool.close()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(request: Request) -> dict[str, str]:
    pool = get_pool(request)
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ready"}


@app.put("/items", response_model=ItemResponse)
async def upsert_item(payload: ItemUpsertRequest, request: Request) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO inventory_items (sku, name, quantity, unit_price_cents)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (sku) DO UPDATE
            SET name = EXCLUDED.name,
                quantity = EXCLUDED.quantity,
                unit_price_cents = EXCLUDED.unit_price_cents,
                updated_at = NOW()
            RETURNING sku, name, quantity, unit_price_cents, updated_at
            """,
            payload.sku,
            payload.name,
            payload.quantity,
            payload.unit_price_cents,
        )
    return ItemResponse(**dict(row))


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    request: Request,
) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT sku, name, quantity, unit_price_cents, updated_at
            FROM inventory_items
            WHERE sku = $1
            """,
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(**dict(row))


@app.post("/items/{sku}/reserve", response_model=ItemResponse)
async def reserve_stock(
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    payload: StockAdjustmentRequest,
    request: Request,
) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow(
                "SELECT sku FROM inventory_items WHERE sku = $1 FOR UPDATE",
                sku,
            )
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Item not found",
                )

            updated = await conn.fetchrow(
                """
                UPDATE inventory_items
                SET quantity = quantity - $1,
                    updated_at = NOW()
                WHERE sku = $2 AND quantity >= $1
                RETURNING sku, name, quantity, unit_price_cents, updated_at
                """,
                payload.quantity,
                sku,
            )
            if updated is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Insufficient inventory",
                )
    return ItemResponse(**dict(updated))


@app.post("/items/{sku}/release", response_model=ItemResponse)
async def release_stock(
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    payload: StockAdjustmentRequest,
    request: Request,
) -> ItemResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        updated = await conn.fetchrow(
            """
            UPDATE inventory_items
            SET quantity = quantity + $1,
                updated_at = NOW()
            WHERE sku = $2
            RETURNING sku, name, quantity, unit_price_cents, updated_at
            """,
            payload.quantity,
            sku,
        )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(**dict(updated))
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim-bookworm AS builder

WORKDIR /build
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/bin:$PATH"

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home appuser

WORKDIR /app
COPY --from=builder /install /usr/local
COPY --chown=10001:10001 app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.8
starlette==0.45.3
uvicorn==0.34.0
pydantic==2.10.6
pydantic-core==2.27.2
asyncpg==0.30.0
httpx==0.28.1
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/db.py ===
```python
import os
import asyncpg


def require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = require_env("DB_HOST")
    port = int(require_env("DB_PORT"))
    database = require_env("DB_NAME")
    user = require_env("DB_USER")
    password = require_env("DB_PASSWORD")

    pool = await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        min_size=2,
        max_size=10,
        command_timeout=5.0,
    )

    async with pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                sku VARCHAR(64) NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                total_price_cents INTEGER NOT NULL CHECK (total_price_cents >= 0),
                status VARCHAR(32) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )

    return pool
```

=== FILE: orders-api/app/models.py ===
```python
from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field


SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class OrderCreateRequest(BaseModel):
    sku: str = Field(..., pattern=SKU_PATTERN)
    quantity: int = Field(..., gt=0)


class OrderResponse(BaseModel):
    id: UUID
    sku: str
    quantity: int
    total_price_cents: int
    status: str
    created_at: datetime
```

=== FILE: orders-api/app/main.py ===
```python
from contextlib import asynccontextmanager
import logging
from uuid import UUID, uuid4

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, Query, Request, status

from app.db import create_db_pool, require_env
from app.models import OrderCreateRequest, OrderResponse

logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    inventory_base_url = require_env("INVENTORY_API_URL").rstrip("/")
    app.state.db_pool = await create_db_pool()
    app.state.http_client = httpx.AsyncClient(
        base_url=inventory_base_url,
        timeout=httpx.Timeout(5.0, connect=2.0),
    )
    try:
        yield
    finally:
        await app.state.http_client.aclose()
        await app.state.db_pool.close()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


def get_http_client(request: Request) -> httpx.AsyncClient:
    return request.app.state.http_client


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz(request: Request) -> dict[str, str]:
    pool = get_pool(request)
    try:
        async with pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    return {"status": "ready"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: OrderCreateRequest, request: Request) -> OrderResponse:
    client = get_http_client(request)
    pool = get_pool(request)

    try:
        reserve_resp = await client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Failed to contact inventory service",
        ) from exc

    if reserve_resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    if reserve_resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient inventory",
        )
    if reserve_resp.status_code != status.HTTP_200_OK:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory service returned an unexpected error",
        )

    item_data = reserve_resp.json()
    unit_price_cents = int(item_data["unit_price_cents"])
    total_price_cents = unit_price_cents * payload.quantity
    order_id = uuid4()

    try:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO orders (id, sku, quantity, total_price_cents, status)
                VALUES ($1, $2, $3, $4, $5)
                RETURNING id, sku, quantity, total_price_cents, status, created_at
                """,
                order_id,
                payload.sku,
                payload.quantity,
                total_price_cents,
                "CONFIRMED",
            )
    except Exception as exc:
        try:
            await client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            logger.exception("Failed to release inventory after order persistence failure")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return OrderResponse(**dict(row))


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: UUID, request: Request) -> OrderResponse:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, sku, quantity, total_price_cents, status, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    return OrderResponse(**dict(row))


@app.get("/orders", response_model=list[OrderResponse])
async def list_orders(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> list[OrderResponse]:
    pool = get_pool(request)
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, sku, quantity, total_price_cents, status, created_at
            FROM orders
            ORDER BY created_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
    return [OrderResponse(**dict(row)) for row in rows]
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim-bookworm AS builder

WORKDIR /build
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/usr/local/bin:$PATH"

RUN groupadd --gid 10001 appgroup && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --create-home appuser

WORKDIR /app
COPY --from=builder /install /usr/local
COPY --chown=10001:10001 app/ ./app/

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: ecommerce
  labels:
    kubernetes.io/metadata.name: ecommerce
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/secrets.yaml ===
```yaml
# Replace placeholder values before applying, or create imperatively via:
# kubectl create secret generic db-credentials -n ecommerce \
#   --from-literal=POSTGRES_DB=ecommerce \
#   --from-literal=POSTGRES_USER=app_user \
#   --from-literal=POSTGRES_PASSWORD="$(openssl rand -base64 32)"
apiVersion: v1
kind: Secret
metadata:
  name: db-credentials
  namespace: ecommerce
type: Opaque
stringData:
  POSTGRES_DB: "<REPLACE_WITH_DB_NAME>"
  POSTGRES_USER: "<REPLACE_WITH_DB_USER>"
  POSTGRES_PASSWORD: "<REPLACE_WITH_STRONG_PASSWORD>"
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: postgres-sa
  namespace: ecommerce
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: ecommerce
  labels:
    app: postgres
spec:
  type: ClusterIP
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
  selector:
    app: postgres
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: ecommerce
  labels:
    app: postgres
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
      serviceAccountName: postgres-sa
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
          image: postgres:16.8-bookworm
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 5432
              name: postgres
          env:
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_DB
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_USER
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_PASSWORD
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
              cpu: "250m"
              memory: "256Mi"
            limits:
              cpu: "1000m"
              memory: "1Gi"
          livenessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 15
            periodSeconds: 10
            timeoutSeconds: 3
          readinessProbe:
            exec:
              command:
                - /bin/sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 5
            periodSeconds: 5
            timeoutSeconds: 3
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
            - name: postgres-run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: postgres-run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
  volumeClaimTemplates:
    - metadata:
        name: postgres-data
      spec:
        accessModes:
          - ReadWriteOnce
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: inventory-api-sa
  namespace: ecommerce
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: ecommerce
  labels:
    app: inventory-api
spec:
  type: ClusterIP
  ports:
    - name: http
      port: 8000
      targetPort: 8000
  selector:
    app: inventory-api
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: ecommerce
  labels:
    app: inventory-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: inventory-api
  template:
    metadata:
      labels:
        app: inventory-api
    spec:
      serviceAccountName: inventory-api-sa
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: inventory-api
          image: inventory-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
              name: http
          env:
            - name: DB_HOST
              value: "postgres.ecommerce.svc.cluster.local"
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_DB
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_USER
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_PASSWORD
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 15
            timeoutSeconds: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
            timeoutSeconds: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: orders-api-sa
  namespace: ecommerce
automountServiceAccountToken: false
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: ecommerce
  labels:
    app: orders-api
spec:
  type: ClusterIP
  ports:
    - name: http
      port: 8000
      targetPort: 8000
  selector:
    app: orders-api
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: ecommerce
  labels:
    app: orders-api
spec:
  replicas: 2
  selector:
    matchLabels:
      app: orders-api
  template:
    metadata:
      labels:
        app: orders-api
    spec:
      serviceAccountName: orders-api-sa
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        runAsGroup: 10001
        fsGroup: 10001
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: orders-api
          image: orders-api:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
              name: http
          env:
            - name: INVENTORY_API_URL
              value: "http://inventory-api.ecommerce.svc.cluster.local:8000"
            - name: DB_HOST
              value: "postgres.ecommerce.svc.cluster.local"
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_DB
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_USER
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: POSTGRES_PASSWORD
          securityContext:
            runAsNonRoot: true
            runAsUser: 10001
            runAsGroup: 10001
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
          resources:
            requests:
              cpu: "100m"
              memory: "128Mi"
            limits:
              cpu: "500m"
              memory: "512Mi"
          livenessProbe:
            httpGet:
              path: /healthz
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 15
            timeoutSeconds: 3
          readinessProbe:
            httpGet:
              path: /readyz
              port: 8000
            initialDelaySeconds: 5
            periodSeconds: 5
            timeoutSeconds: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/network-policies.yaml ===
```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny-all
  namespace: ecommerce
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-dns-egress
  namespace: ecommerce
spec:
  podSelector:
    matchExpressions:
      - key: app
        operator: In
        values:
          - orders-api
          - inventory-api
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
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: postgres-network-policy
  namespace: ecommerce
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
              app: orders-api
        - podSelector:
            matchLabels:
              app: inventory-api
      ports:
        - protocol: TCP
          port: 5432
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: inventory-api-network-policy
  namespace: ecommerce
spec:
  podSelector:
    matchLabels:
      app: inventory-api
  policyTypes:
    - Ingress
    - Egress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: orders-api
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
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: orders-api-network-policy
  namespace: ecommerce
spec:
  podSelector:
    matchLabels:
      app: orders-api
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
              app: inventory-api
      ports:
        - protocol: TCP
          port: 8000
    - to:
        - podSelector:
            matchLabels:
              app: postgres
      ports:
        - protocol: TCP
          port: 5432
```