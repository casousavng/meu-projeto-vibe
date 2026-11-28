=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
asyncpg==0.30.0
httpx==0.28.1
pydantic==2.10.5
```

=== FILE: orders-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: orders-api/app/__init__.py ===
```python
```

=== FILE: orders-api/app/main.py ===
```python
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from uuid import UUID, uuid4

import asyncpg
import httpx
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://app:app@localhost:5432/app",
)
INVENTORY_API_URL = os.getenv(
    "INVENTORY_API_URL",
    "http://localhost:8001",
)

db_pool: asyncpg.Pool | None = None


class OrderItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class CreateOrderRequest(BaseModel):
    items: list[OrderItem] = Field(min_length=1)


class OrderResponse(BaseModel):
    id: UUID
    status: str
    items: list[OrderItem]
    created_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool

    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)

    async with db_pool.acquire() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id UUID PRIMARY KEY,
                status VARCHAR(32) NOT NULL,
                items JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL
            )
            """
        )

    yield

    await db_pool.close()


app = FastAPI(
    title="Orders API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post(
    "/orders",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_order(request: CreateOrderRequest):
    inventory_payload = {
        "items": [
            {"sku": item.sku, "quantity": item.quantity}
            for item in request.items
        ]
    }

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.post(
                f"{INVENTORY_API_URL.rstrip('/')}/reserve",
                json=inventory_payload,
            )

        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except ValueError:
                detail = response.text

            raise HTTPException(
                status_code=response.status_code,
                detail=f"Inventory reservation failed: {detail}",
            )

    except httpx.RequestError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Inventory API is unavailable",
        ) from exc

    order_id = uuid4()
    created_at = datetime.now(timezone.utc)
    items = [item.model_dump() for item in request.items]

    assert db_pool is not None
    async with db_pool.acquire() as connection:
        await connection.execute(
            """
            INSERT INTO orders (id, status, items, created_at)
            VALUES ($1, $2, $3::jsonb, $4)
            """,
            order_id,
            "confirmed",
            json.dumps(items),
            created_at,
        )

    return OrderResponse(
        id=order_id,
        status="confirmed",
        items=request.items,
        created_at=created_at,
    )


@app.get("/orders/{order_id}", response_model=OrderResponse)
async def get_order(order_id: UUID):
    assert db_pool is not None

    async with db_pool.acquire() as connection:
        row = await connection.fetchrow(
            """
            SELECT id, status, items, created_at
            FROM orders
            WHERE id = $1
            """,
            order_id,
        )

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found",
        )

    return OrderResponse(
        id=row["id"],
        status=row["status"],
        items=[OrderItem(**item) for item in row["items"]],
        created_at=row["created_at"],
    )
```

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.115.6
uvicorn[standard]==0.34.0
asyncpg==0.30.0
pydantic==2.10.5
```

=== FILE: inventory-api/Dockerfile ===
```dockerfile
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8001

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001"]
```

=== FILE: inventory-api/app/__init__.py ===
```python
```

=== FILE: inventory-api/app/main.py ===
```python
import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://app:app@localhost:5432/app",
)

db_pool: asyncpg.Pool | None = None


class ReservationItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class ReserveRequest(BaseModel):
    items: list[ReservationItem] = Field(min_length=1)


class ReservedItem(BaseModel):
    sku: str
    quantity: int


class ReserveResponse(BaseModel):
    reserved: list[ReservedItem]


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool

    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)

    async with db_pool.acquire() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku VARCHAR(100) PRIMARY KEY,
                quantity INTEGER NOT NULL CHECK (quantity >= 0)
            )
            """
        )

        await connection.executemany(
            """
            INSERT INTO inventory (sku, quantity)
            VALUES ($1, $2)
            ON CONFLICT (sku) DO NOTHING
            """,
            [
                ("SKU-RED", 100),
                ("SKU-BLUE", 50),
                ("SKU-GREEN", 25),
            ],
        )

    yield

    await db_pool.close()


app = FastAPI(
    title="Inventory API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/inventory")
async def list_inventory():
    assert db_pool is not None

    async with db_pool.acquire() as connection:
        rows = await connection.fetch(
            """
            SELECT sku, quantity
            FROM inventory
            ORDER BY sku
            """
        )

    return [
        {"sku": row["sku"], "quantity": row["quantity"]}
        for row in rows
    ]


@app.post("/reserve", response_model=ReserveResponse)
async def reserve_inventory(request: ReserveRequest):
    assert db_pool is not None

    async with db_pool.acquire() as connection:
        async with connection.transaction():
            reserved: list[ReservedItem] = []

            for item in request.items:
                row = await connection.fetchrow(
                    """
                    SELECT sku, quantity
                    FROM inventory
                    WHERE sku = $1
                    FOR UPDATE
                    """,
                    item.sku,
                )

                if row is None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Unknown SKU: {item.sku}",
                    )

                if row["quantity"] < item.quantity:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"Insufficient inventory for {item.sku}. "
                            f"Available: {row['quantity']}, "
                            f"requested: {item.quantity}"
                        ),
                    )

                await connection.execute(
                    """
                    UPDATE inventory
                    SET quantity = quantity - $1
                    WHERE sku = $2
                    """,
                    item.quantity,
                    item.sku,
                )

                reserved.append(
                    ReservedItem(
                        sku=item.sku,
                        quantity=item.quantity,
                    )
                )

    return ReserveResponse(reserved=reserved)
```

=== FILE: docker-compose.yml ===
```yaml
services:
  postgres:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: app
      POSTGRES_USER: app
      POSTGRES_PASSWORD: app
    ports:
      - "5432:5432"
    volumes:
      - postgres-data:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U app -d app"]
      interval: 5s
      timeout: 5s
      retries: 10

  inventory-api:
    build:
      context: ./inventory-api
    environment:
      DATABASE_URL: postgresql://app:app@postgres:5432/app
    ports:
      - "8001:8001"
    depends_on:
      postgres:
        condition: service_healthy

  orders-api:
    build:
      context: ./orders-api
    environment:
      DATABASE_URL: postgresql://app:app@postgres:5432/app
      INVENTORY_API_URL: http://inventory-api:8001
    ports:
      - "8000:8000"
    depends_on:
      postgres:
        condition: service_healthy
      inventory-api:
        condition: service_started

volumes:
  postgres-data:
```

=== FILE: k8s/namespace.yaml ===
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: commerce
```

=== FILE: k8s/postgres-secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
  namespace: commerce
type: Opaque
stringData:
  POSTGRES_DB: app
  POSTGRES_USER: app
  POSTGRES_PASSWORD: app
```

=== FILE: k8s/postgres.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-data
  namespace: commerce
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 5Gi
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
  namespace: commerce
spec:
  replicas: 1
  selector:
    matchLabels:
      app: postgres
  template:
    metadata:
      labels:
        app: postgres
    spec:
      containers:
        - name: postgres
          image: postgres:16-alpine
          ports:
            - name: postgres
              containerPort: 5432
          envFrom:
            - secretRef:
                name: postgres-secret
          volumeMounts:
            - name: postgres-data
              mountPath: /var/lib/postgresql/data
          readinessProbe:
            exec:
              command:
                - sh
                - -c
                - pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"
            initialDelaySeconds: 5
            periodSeconds: 5
      volumes:
        - name: postgres-data
          persistentVolumeClaim:
            claimName: postgres-data
---
apiVersion: v1
kind: Service
metadata:
  name: postgres
  namespace: commerce
spec:
  selector:
    app: postgres
  ports:
    - name: postgres
      port: 5432
      targetPort: postgres
```

=== FILE: k8s/inventory-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inventory-api
  namespace: commerce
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
      containers:
        - name: inventory-api
          image: inventory-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8001
          env:
            - name: DATABASE_URL
              value: postgresql://app:app@postgres:5432/app
          readinessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 15
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: inventory-api
  namespace: commerce
spec:
  selector:
    app: inventory-api
  ports:
    - name: http
      port: 8001
      targetPort: http
```

=== FILE: k8s/orders-api.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: orders-api
  namespace: commerce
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
      containers:
        - name: orders-api
          image: orders-api:latest
          imagePullPolicy: IfNotPresent
          ports:
            - name: http
              containerPort: 8000
          env:
            - name: DATABASE_URL
              value: postgresql://app:app@postgres:5432/app
            - name: INVENTORY_API_URL
              value: http://inventory-api:8001
          readinessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 5
            periodSeconds: 5
          livenessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 15
            periodSeconds: 10
---
apiVersion: v1
kind: Service
metadata:
  name: orders-api
  namespace: commerce
spec:
  selector:
    app: orders-api
  ports:
    - name: http
      port: 8000
      targetPort: http
  type: ClusterIP
```

=== FILE: README.md ===
```markdown
# Orders and Inventory Microservices

This project contains two FastAPI services backed by PostgreSQL:

- `orders-api`: creates and retrieves orders.
- `inventory-api`: reserves inventory using row-level database locks.

The `orders-api` calls `inventory-api` over HTTP before persisting a confirmed order.

## Run locally with Docker Compose

```bash
docker compose up --build
```

The APIs will be available at:

- Orders API: http://localhost:8000
- Inventory API: http://localhost:8001
- Orders OpenAPI UI: http://localhost:8000/docs
- Inventory OpenAPI UI: http://localhost:8001/docs

Example order:

```bash
curl -X POST http://localhost:8000/orders \
  -H 'Content-Type: application/json' \
  -d '{
    "items": [
      {"sku": "SKU-RED", "quantity": 2},
      {"sku": "SKU-BLUE", "quantity": 1}
    ]
  }'
```

Check inventory:

```bash
curl http://localhost:8001/inventory
```

## Deploy to Kubernetes

Build the images and make them available to the Kubernetes cluster:

```bash
docker build -t orders-api:latest ./orders-api
docker build -t inventory-api:latest ./inventory-api
```

For a local cluster such as Minikube:

```bash
minikube image load orders-api:latest
minikube image load inventory-api:latest
```

Apply the manifests:

```bash
kubectl apply -f k8s/
```

Check deployment status:

```bash
kubectl -n commerce get pods
kubectl -n commerce get services
```

Forward the orders service locally:

```bash
kubectl -n commerce port-forward service/orders-api 8000:8000
```

Then access the API at http://localhost:8000.
```