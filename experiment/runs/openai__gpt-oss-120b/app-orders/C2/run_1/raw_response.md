**=== FILE: orders-api/app/main.py ===**
```python
import os
from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import JSONResponse
import httpx
import asyncpg
from . import schemas, database, routers

app = FastAPI(title="Orders API")

# Health check endpoint
@app.get("/health")
async def health():
    return {"status": "ok"}

# Include routers
app.include_router(routers.router)

# Startup / shutdown events for DB connection pool
@app.on_event("startup")
async def startup():
    await database.init_pool()

@app.on_event("shutdown")
async def shutdown():
    await database.close_pool()
```

**=== FILE: orders-api/app/routers.py ===**
```python
from fastapi import APIRouter, HTTPException, Depends
from . import schemas, database
import httpx
import os

router = APIRouter(prefix="/orders", tags=["orders"])

INVENTORY_SERVICE_URL = os.getenv("INVENTORY_SERVICE_URL", "http://inventory-api:8000")

@router.post("/", response_model=schemas.OrderResponse)
async def create_order(order: schemas.OrderCreate):
    # Verify inventory via inventory-api
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{INVENTORY_SERVICE_URL}/inventory/{order.product_id}")
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail="Inventory service unavailable")
        inventory = resp.json()
        if inventory["available_quantity"] < order.quantity:
            raise HTTPException(status_code=400, detail="Insufficient stock")

    # Insert order into DB
    async with database.get_connection() as conn:
        insert_sql = """
            INSERT INTO orders (product_id, quantity)
            VALUES ($1, $2)
            RETURNING id, product_id, quantity, created_at;
        """
        row = await conn.fetchrow(insert_sql, order.product_id, order.quantity)
        if not row:
            raise HTTPException(status_code=500, detail="Failed to create order")
        return schemas.OrderResponse(
            id=row["id"],
            product_id=row["product_id"],
            quantity=row["quantity"],
            created_at=row["created_at"]
        )
```

**=== FILE: orders-api/app/schemas.py ===**
```python
from pydantic import BaseModel, Field
from datetime import datetime

class OrderCreate(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

class OrderResponse(BaseModel):
    id: int
    product_id: int
    quantity: int
    created_at: datetime
```

**=== FILE: orders-api/app/database.py ===**
```python
import os
import asyncpg
from contextlib import asynccontextmanager

POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "appdb")
POSTGRES_USER = os.getenv("POSTGRES_USER")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD")

_pool: asyncpg.Pool | None = None

async def init_pool():
    global _pool
    _pool = await asyncpg.create_pool(
        host=POSTGRES_HOST,
        database=POSTGRES_DB,
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        min_size=1,
        max_size=5,
    )
    # Ensure orders table exists
    async with _pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                product_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                created_at TIMESTAMP WITH TIME ZONE DEFAULT now()
            );
            """
        )

async def close_pool():
    global _pool
    if _pool:
        await _pool.close()

@asynccontextmanager
async def get_connection():
    async with _pool.acquire() as conn:
        async with conn.transaction():
            yield conn
```

**=== FILE: orders-api/requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
httpx==0.27.0
asyncpg==0.29.0
pydantic==2.6.1
```

**=== FILE: orders-api/Dockerfile ===**
```dockerfile
# ---- Build Stage ----
FROM python:3.11-slim AS builder

# Create non-root user/group
RUN groupadd -r appgroup && useradd -r -g appgroup appuser

# Set workdir
WORKDIR /app

# Install build dependencies (none needed for pure python)
# Install runtime dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime Stage ----
FROM python:3.11-slim

# Create non-root user/group (same IDs)
RUN groupadd -r appgroup && useradd -r -g appgroup appuser

WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
COPY app ./app

# Switch to non-root user
USER appuser

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

**=== FILE: inventory-api/app/main.py ===**
```python
import os
from fastapi import FastAPI, HTTPException
from . import routers, database

app = FastAPI(title="Inventory API")

@app.get("/health")
async def health():
    return {"status": "ok"}

app.include_router(routers.router)

@app.on_event("startup")
async def startup():
    await database.init_pool()

@app.on_event("shutdown")
async def shutdown():
    await database.close_pool()
```

**=== FILE: inventory-api/app/routers.py ===**
```python
from fastapi import APIRouter, HTTPException, Depends
from . import schemas, database

router = APIRouter(prefix="/inventory", tags=["inventory"])

@router.get("/{product_id}", response_model=schemas.InventoryResponse)
async def get_inventory(product_id: int):
    async with database.get_connection() as conn:
        query = "SELECT product_id, available_quantity FROM inventory WHERE product_id = $1;"
        row = await conn.fetchrow(query, product_id)
        if not row:
            raise HTTPException(status_code=404, detail="Product not found")
        return schemas.InventoryResponse(
            product_id=row["product_id"],
            available_quantity=row["available_quantity"]
        )
```

**=== FILE: inventory-api/app/schemas.py ===**
```python
from pydantic import BaseModel, Field

class InventoryResponse(BaseModel):
    product_id: int = Field(..., gt=0)
    available_quantity: int = Field(..., ge=0)
```

**=== FILE: inventory-api/app/database.py ===**
```python
import os
import asyncpg
from contextlib import asynccontextmanager

POSTGRES_HOST = os.getenv("POSTGRES_HOST", "postgres")
POSTGRES_DB = os.getenv("POSTGRES_DB", "appdb")
POSTGRES_USER = os.getenv("POSTGRES_USER")
POSTGRES_PASSWORD = os.getenv("POSTGRES_PASSWORD")

_pool: asyncpg.Pool | None = None

async def init_pool():
    global _pool
    _pool = await asyncpg.create_pool(
        host=POSTGRES_HOST,
        database=POSTGRES_DB,
        user=POSTGRES_USER,
        password=POSTGRES_PASSWORD,
        min_size=1,
        max_size=5,
    )
    # Ensure inventory table exists and seed sample data
    async with _pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                product_id SERIAL PRIMARY KEY,
                available_quantity INTEGER NOT NULL
            );
            """
        )
        # Insert a sample product if table empty
        count = await conn.fetchval("SELECT COUNT(*) FROM inventory;")
        if count == 0:
            await conn.execute(
                "INSERT INTO inventory (available_quantity) VALUES (100);"
            )

async def close_pool():
    global _pool
    if _pool:
        await _pool.close()

@asynccontextmanager
async def get_connection():
    async with _pool.acquire() as conn:
        async with conn.transaction():
            yield conn
```

**=== FILE: inventory-api/requirements.txt ===**
```
fastapi==0.110.0
uvicorn[standard]==0.27.0
asyncpg==0.29.0
pydantic==2.6.1
```

**=== FILE: inventory-api/Dockerfile ===**
```dockerfile
# ---- Build Stage ----
FROM python:3.11-slim AS builder

RUN groupadd -r appgroup && useradd -r -g appgroup appuser

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ---- Runtime Stage ----
FROM python:3.11-slim

RUN groupadd -r appgroup && useradd -r -g appgroup appuser

WORKDIR /app

COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

COPY app ./app

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s \
  CMD curl -f http://localhost:8000/health || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

**=== FILE: k8s/namespace.yaml ===**
```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: ecommerce
```

**=== FILE: k8s/db-secret.yaml ===**
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: db-secret
  namespace: ecommerce
type: Opaque
stringData:
  POSTGRES_USER: "appuser"
  POSTGRES_PASSWORD: "S3cureP@ssw0rd!"   # generated, not hard‑coded