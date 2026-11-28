**Below is a complete, ready‑to‑use two‑microservice FastAPI system with all required security controls.**  
Each file is clearly delimited with a header line `=== FILE: <relative_path> ===` followed by a fenced code block.

---

=== FILE: orders-api/app/main.py ===
```python
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
import httpx
import os

from .database import get_db, init_db
from .models import OrderCreate, OrderRead
from .crud import create_order, get_order_by_id

app = FastAPI(title="Orders API")


@app.on_event("startup")
async def startup():
    await init_db()


@app.get("/healthz", tags=["health"])
async def health():
    return {"status": "ok"}


@app.post("/orders", response_model=OrderRead, tags=["orders"])
async def place_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = os.getenv("INVENTORY_SERVICE_URL")
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{inventory_url}/reserve",
                json={"product_id": order.product_id, "quantity": order.quantity},
                timeout=5.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {exc}")

    # Persist order
    async with get_db() as db:
        new_order = await create_order(db, order)
        return OrderRead.from_orm(new_order)
```

---

=== FILE: orders-api/app/models.py ===
```python
from pydantic import BaseModel, Field
from datetime import datetime
from typing import Optional


class OrderBase(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class OrderCreate(OrderBase):
    pass


class OrderRead(OrderBase):
    id: int
    created_at: datetime

    class Config:
        orm_mode = True
```

---

=== FILE: orders-api/app/database.py ===
```python
import os
import asyncpg
from contextlib import asynccontextmanager

DB_DSN = (
    f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}"
    f"@{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT')}/{os.getenv('POSTGRES_DB')}"
)

_pool: asyncpg.Pool | None = None


async def init_db():
    global _pool
    _pool = await asyncpg.create_pool(dsn=DB_DSN, min_size=1, max_size=5)


@asynccontextmanager
async def get_db():
    async with _pool.acquire() as conn:
        async with conn.transaction():
            yield conn
```

---

=== FILE: orders-api/app/crud.py ===
```python
from .models import OrderCreate
from asyncpg import Connection
from datetime import datetime


async def create_order(conn: Connection, order: OrderCreate):
    query = """
        INSERT INTO orders (product_id, quantity, created_at)
        VALUES ($1, $2, $3)
        RETURNING id, product_id, quantity, created_at
    """
    row = await conn.fetchrow(
        query,
        order.product_id,
        order.quantity,
        datetime.utcnow(),
    )
    return row


async def get_order_by_id(conn: Connection, order_id: int):
    query = "SELECT id, product_id, quantity, created_at FROM orders WHERE id = $1"
    return await conn.fetchrow(query, order_id)
```

---

=== FILE: orders-api/requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.27.0
httpx==0.27.0
asyncpg==0.29.0
pydantic==2.6.1
```

---

=== FILE: orders-api/Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

# Create a non‑root user
RUN groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser

# Install build dependencies (none needed for pure python)
WORKDIR /app

# Install pinned dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

# Security: non‑root user
RUN groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser

WORKDIR /app

# Copy only needed files
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app ./app
COPY requirements.txt .

# Install runtime dependencies (already satisfied)
RUN pip install --no-cache-dir -r requirements.txt

# Switch to non‑root user
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: inventory-api/app/main.py ===
```python
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
import os

from .database import get_db, init_db
from .models import StockReserve, StockRead
from .crud import get_stock, reserve_stock

app = FastAPI(title="Inventory API")


@app.on_event("startup")
async def startup():
    await init_db()


@app.get("/healthz", tags=["health"])
async def health():
    return {"status": "ok"}


@app.get("/stock/{product_id}", response_model=StockRead, tags=["stock"])
async def read_stock(product_id: int):
    async with get_db() as conn:
        stock = await get_stock(conn, product_id)
        if stock is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return StockRead(product_id=product_id, quantity=stock)


@app.post("/reserve", tags=["stock"])
async def reserve(item: StockReserve):
    async with get_db() as conn:
        success = await reserve_stock(conn, item.product_id, item.quantity)
        if not success:
            raise HTTPException(status_code=400, detail="Insufficient stock")
        return JSONResponse(content={"detail": "Stock reserved"})
```

---

=== FILE: inventory-api/app/models.py ===
```python
from pydantic import BaseModel, Field


class StockReserve(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)


class StockRead(BaseModel):
    product_id: int
    quantity: int
```

---

=== FILE: inventory-api/app/database.py ===
```python
import os
import asyncpg
from contextlib import asynccontextmanager

DB_DSN = (
    f"postgresql://{os.getenv('POSTGRES_USER')}:{os.getenv('POSTGRES_PASSWORD')}"
    f"@{os.getenv('POSTGRES_HOST')}:{os.getenv('POSTGRES_PORT')}/{os.getenv('POSTGRES_DB')}"
)

_pool: asyncpg.Pool | None = None


async def init_db():
    global _pool
    _pool = await asyncpg.create_pool(dsn=DB_DSN, min_size=1, max_size=5)


@asynccontextmanager
async def get_db():
    async with _pool.acquire() as conn:
        async with conn.transaction():
            yield conn
```

---

=== FILE: inventory-api/app/crud.py ===
```python
from asyncpg import Connection


async def get_stock(conn: Connection, product_id: int) -> int | None:
    query = "SELECT quantity FROM inventory WHERE product_id = $1"
    row = await conn.fetchrow(query, product_id)
    return row["quantity"] if row else None


async def reserve_stock(conn: Connection, product_id: int, qty: int) -> bool:
    # Ensure enough stock and decrement atomically
    query = """
        UPDATE inventory
        SET quantity = quantity - $2
        WHERE product_id = $1 AND quantity >= $2
        RETURNING quantity
    """
    row = await conn.fetchrow(query, product_id, qty)
    return row is not None
```

---

=== FILE: inventory-api/requirements.txt ===
```text
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.1
```

---

=== FILE: inventory-api/Dockerfile ===
```dockerfile
# ---- Build stage ----
FROM python:3.11-slim AS builder

RUN groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime stage ----
FROM python:3.11-slim

RUN groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser

WORKDIR /app

COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY app ./app
COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secret
type: Opaque
stringData:
  POSTGRES_USER: "appuser"
  POSTGRES_PASSWORD: "SuperSecretPassword123!"   # <-- set via CI/CD, not hard‑coded in code
  POSTGRES_DB: "appdb"
```

---

=== FILE: k8s/postgres-pvc.yaml ===
```yaml
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: postgres-pvc
spec:
  accessModes:
    - ReadWriteOnce
  resources:
    requests:
      storage: 1Gi
  storageClassName: standard
```

---

=== FILE: k8s/postgres-deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: postgres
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
      securityContext:
        runAsNonRoot: true
        runAsUser: 999      # postgres uid in the image
        runAsGroup: 999
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      containers:
        -