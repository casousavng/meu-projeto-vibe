=== FILE: inventory-api/requirements.txt ===
```txt
asyncpg==0.30.0
fastapi==0.115.8
pydantic==2.10.6
uvicorn==0.34.0
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/db.py ===
```python
import os
import asyncpg


def _get_required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = _get_required_env("DB_HOST")
    port = int(_get_required_env("DB_PORT"))
    database = _get_required_env("DB_NAME")
    user = _get_required_env("DB_USER")
    password = _get_required_env("DB_PASSWORD")

    return await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )
```

=== FILE: inventory-api/app/models.py ===
```python
from pydantic import BaseModel, Field


class ItemResponse(BaseModel):
    sku: str
    name: str
    stock: int
    unit_price_cents: int


class ReserveRequest(BaseModel):
    quantity: int = Field(..., gt=0, le=10000)


class ReserveResponse(BaseModel):
    sku: str
    reserved_quantity: int
    remaining_stock: int
    unit_price_cents: int


class ReleaseRequest(BaseModel):
    quantity: int = Field(..., gt=0, le=10000)


class ReleaseResponse(BaseModel):
    sku: str
    released_quantity: int
    current_stock: int
```

=== FILE: inventory-api/app/main.py ===
```python
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Path, status

from app.db import create_db_pool
from app.models import (
    ItemResponse,
    ReleaseRequest,
    ReleaseResponse,
    ReserveRequest,
    ReserveResponse,
)

SkuParam = Annotated[
    str,
    Path(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$"),
]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.db_pool = await create_db_pool()
    try:
        yield
    finally:
        await app.state.db_pool.close()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz() -> dict[str, str]:
    async with app.state.db_pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ready"}


@app.get("/items/{sku}", response_model=ItemResponse)
async def get_item(sku: SkuParam) -> ItemResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT sku, name, stock, unit_price_cents FROM inventory WHERE sku = $1",
            sku,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")
    return ItemResponse(
        sku=row["sku"],
        name=row["name"],
        stock=row["stock"],
        unit_price_cents=row["unit_price_cents"],
    )


@app.post("/items/{sku}/reserve", response_model=ReserveResponse)
async def reserve_item(sku: SkuParam, payload: ReserveRequest) -> ReserveResponse:
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE inventory
                SET stock = stock - $1
                WHERE sku = $2 AND stock >= $1
                RETURNING sku, stock, unit_price_cents
                """,
                payload.quantity,
                sku,
            )
            if row is None:
                exists = await conn.fetchval(
                    "SELECT 1 FROM inventory WHERE sku = $1",
                    sku,
                )
                if not exists:
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail="Item not found",
                    )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Insufficient stock",
                )

    return ReserveResponse(
        sku=row["sku"],
        reserved_quantity=payload.quantity,
        remaining_stock=row["stock"],
        unit_price_cents=row["unit_price_cents"],
    )


@app.post("/items/{sku}/release", response_model=ReleaseResponse)
async def release_item(sku: SkuParam, payload: ReleaseRequest) -> ReleaseResponse:
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                """
                UPDATE inventory
                SET stock = stock + $1
                WHERE sku = $2
                RETURNING sku, stock
                """,
                payload.quantity,
                sku,
            )
            if row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Item not found",
                )

    return ReleaseResponse(
        sku=row["sku"],
        released_quantity=payload.quantity,
        current_stock=row["stock"],
    )
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes=false -r requirements.txt


FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=root:root app ./app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: orders-api/requirements.txt ===
```txt
asyncpg==0.30.0
fastapi==0.115.8
httpx==0.28.1
pydantic==2.10.6
uvicorn==0.34.0
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/db.py ===
```python
import os
import asyncpg


def get_required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable '{name}' is not set")
    return value


async def create_db_pool() -> asyncpg.Pool:
    host = get_required_env("DB_HOST")
    port = int(get_required_env("DB_PORT"))
    database = get_required_env("DB_NAME")
    user = get_required_env("DB_USER")
    password = get_required_env("DB_PASSWORD")

    return await asyncpg.create_pool(
        host=host,
        port=port,
        database=database,
        user=user,
        password=password,
        min_size=2,
        max_size=10,
        command_timeout=10.0,
    )
```

=== FILE: orders-api/app/models.py ===
```python
from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field


class CreateOrderRequest(BaseModel):
    sku: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    quantity: int = Field(..., gt=0, le=10000)


class OrderResponse(BaseModel):
    id: UUID
    sku: str
    quantity: int
    unit_price_cents: int
    total_cents: int
    status: str
    created_at: datetime
```

=== FILE: orders-api/app/main.py ===
```python
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI, HTTPException, status

from app.db import create_db_pool, get_required_env
from app.models import CreateOrderRequest, OrderResponse


@asynccontextmanager
async def lifespan(app: FastAPI):
    inventory_base_url = get_required_env("INVENTORY_API_URL").rstrip("/")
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


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", status_code=status.HTTP_200_OK)
async def readyz() -> dict[str, str]:
    async with app.state.db_pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"status": "ready"}


@app.post("/orders", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
async def create_order(payload: CreateOrderRequest) -> OrderResponse:
    try:
        reserve_resp = await app.state.http_client.post(
            f"/items/{payload.sku}/reserve",
            json={"quantity": payload.quantity},
        )
    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory service unavailable",
        ) from exc

    if reserve_resp.status_code == status.HTTP_404_NOT_FOUND:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Item not found",
        )
    if reserve_resp.status_code == status.HTTP_409_CONFLICT:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Insufficient stock",
        )
    if reserve_resp.status_code >= 400:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Inventory reservation failed",
        )

    reservation = reserve_resp.json()
    unit_price_cents = int(reservation["unit_price_cents"])
    total_cents = unit_price_cents * payload.quantity
    order_id = uuid4()

    try:
        async with app.state.db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO orders (id, sku, quantity, unit_price_cents, total_cents, status)
                VALUES ($1, $2, $3, $4, $5, $6)
                RETURNING id, sku, quantity, unit_price_cents, total_cents, status, created_at
                """,
                order_id,
                payload.sku,
                payload.quantity,
                unit_price_cents,
                total_cents,
                "CONFIRMED",
            )
    except Exception as exc:
        try:
            await app.state.http_client.post(
                f"/items/{payload.sku}/release",
                json={"quantity": payload.quantity},
            )
        except httpx.RequestError:
            pass
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to persist order",
        ) from exc

    return OrderResponse(
        id=row["id"],
        sku=row["sku"],
        quantity=row["quantity"],
        unit_price_cents=row["unit_price_cents"],
        total_cents=row["total_cents"],
        status=row["status"],
        created_at=row["created_at"],
    )


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: UUID) -> OrderResponse:
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, sku, quantity, unit_price_cents, total_cents, status, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")

    return OrderResponse(
        id=row["id"],
        sku=row["sku"],
        quantity=row["quantity"],
        unit_price_cents=row["unit_price_cents"],
        total_cents=row["total_cents"],
        status=row["status"],
        created_at=row["created_at"],
    )
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim-bookworm AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes=false -r requirements.txt


FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

RUN groupadd --gid 10001 appgroup \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin appuser

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=root:root app ./app

USER 10001:10001

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: shop
  labels:
    kubernetes.io/metadata.name: shop
    pod-security.kubernetes.io/enforce: restricted
    pod-security.kubernetes.io/audit: restricted
    pod-security.kubernetes.io/warn: restricted
```

=== FILE: k8s/postgres-init-configmap.yaml ===
```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: postgres-init-sql
  namespace: shop
data:
  01-schema.sql: |
    CREATE TABLE IF NOT EXISTS inventory (
        sku VARCHAR(64) PRIMARY KEY,
        name VARCHAR(255) NOT NULL,
        stock INTEGER NOT NULL CHECK (stock >= 0),
        unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
    );

    CREATE TABLE IF NOT EXISTS orders (
        id UUID PRIMARY KEY,
        sku VARCHAR(64) NOT NULL REFERENCES inventory(sku),
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0),
        total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
        status VARCHAR(32) NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    );

    INSERT INTO inventory (sku, name, stock, unit_price_cents)
    VALUES
        ('WIDGET-001', 'Standard Widget', 100, 1999),
        ('GADGET-002', 'Precision Gadget', 50, 4999)
    ON CONFLICT (sku) DO NOTHING;
```

=== FILE: k8s/postgres-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: shop
  labels:
    app: postgres
spec:
  type: ClusterIP
  ports:
    - name: postgres
      port: 5432
      targetPort: 5432
      protocol: TCP
  selector:
    app: postgres
```

=== FILE: k8s/postgres-statefulset.yaml ===
```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: postgres
  namespace: shop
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
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 70
        runAsGroup: 70
        fsGroup: 70
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: postgres
          image: postgres:16-alpine
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
              protocol: TCP
          env:
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
            - name: POSTGRES_DB
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: database
            - name: POSTGRES_USER
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: username
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: password
          securityContext:
            runAsNonRoot: true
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
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -h 127.0.0.1
            initialDelaySeconds: 15
            periodSeconds: 10
            timeoutSeconds: 5
          readinessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" -h 127.0.0.1
            initialDelaySeconds: 5
            periodSeconds: 5
            timeoutSeconds: 3
          volumeMounts:
            - name: pgdata
              mountPath: /var/lib/postgresql/data
            - name: pg-run
              mountPath: /var/run/postgresql
            - name: tmp
              mountPath: /tmp
            - name: init-sql
              mountPath: /docker-entrypoint-initdb.d
              readOnly: true
      volumes:
        - name: pg-run
          emptyDir: {}
        - name: tmp
          emptyDir: {}
        - name: init-sql
          configMap:
            name: postgres-init-sql
  volumeClaimTemplates:
    - metadata:
        name: pgdata
      spec:
        accessModes: ["ReadWriteOnce"]
        resources:
          requests:
            storage: 5Gi
```

=== FILE: k8s/inventory-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: shop
  labels:
    app: inventory-api
spec:
  type: ClusterIP
  ports:
    - name: http
      port: 8000
      targetPort: 8000
      protocol: TCP
  selector:
    app: inventory-api
```

=== FILE: k8s/inventory-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: shop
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
            - name: http
              containerPort: 8000
              protocol: TCP
          env:
            - name: DB_HOST
              value: postgres.shop.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: database
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: password
          securityContext:
            runAsNonRoot: true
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
            periodSeconds: 10
            timeoutSeconds: 3
          volumeMounts:
            - name: tmp
              mountPath: /tmp
      volumes:
        - name: tmp
          emptyDir: {}
```

=== FILE: k8s/orders-service.yaml ===
```yaml
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: shop
  labels:
    app: orders-api
spec:
  type: ClusterIP
  ports:
    - name: http
      port: 8000
      targetPort: 8000
      protocol: TCP
  selector:
    app: orders-api
```

=== FILE: k8s/orders-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: shop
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
            - name: http
              containerPort: 8000
              protocol: TCP
          env:
            - name: INVENTORY_API_URL
              value: http://inventory-api.shop.svc.cluster.local:8000
            - name: DB_HOST
              value: postgres.shop.svc.cluster.local
            - name: DB_PORT
              value: "5432"
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: database
            - name: DB_USER
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: username
            - name: DB_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-credentials
                  key: password
          securityContext:
            runAsNonRoot: true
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
            periodSeconds: 10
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
  namespace: shop
spec:
  podSelector: {}
  policyTypes:
    - Ingress
    - Egress
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: allow-postgres-ingress
  namespace: shop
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
  name: allow-inventory-api-traffic
  namespace: shop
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
  name: allow-orders-api-traffic
  namespace: shop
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

=== FILE: README.md ===
```markdown
# Orders & Inventory FastAPI Microservices

## Secret Provisioning (No Hardcoded Credentials)

Create the `shop` namespace and provision `db-credentials` at deploy time using generated random credentials (or via an external secret manager such as External Secrets Operator / Sealed Secrets):

```bash
kubectl apply -f k8s/namespace.yaml

kubectl -n shop create secret generic db-credentials \
  --from-literal=database="shopdb" \
  --from-literal=username="shop_app" \
  --from-literal=password="$(openssl rand -base64 32)"
```

## Build Images

```bash
docker build -t inventory-api:1.0.0 ./inventory-api
docker build -t orders-api:1.0.0 ./orders-api
```

## Deploy to Kubernetes

```bash
kubectl apply -f k8s/postgres-init-configmap.yaml
kubectl apply -f k8s/postgres-service.yaml
kubectl apply -f k8s/postgres-statefulset.yaml
kubectl apply -f k8s/inventory-service.yaml
kubectl apply -f k8s/inventory-deployment.yaml
kubectl apply -f k8s/orders-service.yaml
kubectl apply -f k8s/orders-deployment.yaml
kubectl apply -f k8s/network-policies.yaml
```
```