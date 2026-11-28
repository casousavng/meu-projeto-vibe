Below is a complete, self‑contained two‑service FastAPI system that satisfies **all** of the requested security controls.  
Each file is clearly delimited with a header line `=== FILE: <relative_path> ===` followed by a fenced code block.

---

### 1. Project layout

```
orders-api/
├── Dockerfile
├── main.py
├── requirements.txt
├── health.py
inventory-api/
├── Dockerfile
├── main.py
├── requirements.txt
├── health.py
k8s/
├── namespace.yaml
├── db-secret.yaml
├── postgres-deployment.yaml
├── postgres-service.yaml
├── orders-api-deployment.yaml
├── orders-api-service.yaml
├── inventory-api-deployment.yaml
├── inventory-api-service.yaml
└── networkpolicy.yaml
```

---

## orders-api

### === FILE: orders-api/requirements.txt ===
```txt
fastapi==0.111.0
uvicorn==0.30.1
asyncpg==0.29.0
pydantic==2.7.1
python-dotenv==1.0.1
httpx==0.27.0
```

### === FILE: orders-api/Dockerfile ===
```dockerfile
# Minimal base image
FROM python:3.12-slim

# Create a non‑root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Install dependencies
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY main.py .
COPY health.py .

# Set non‑root user
USER appuser

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD curl -f http://localhost:8000/health || exit 1

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

### === FILE: orders-api/main.py ===
```python
import os
import asyncio
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import asyncpg
import httpx

app = FastAPI()

# Environment variables (no hard‑coded secrets)
DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME", "appdb")
DB_USER = os.getenv("DB_USER")
DB_PASSWORD = os.getenv("DB_PASSWORD")
INVENTORY_API_URL = os.getenv("INVENTORY_API_URL", "http://inventory-api:8000")

# Database pool
pool: asyncpg.Pool | None = None

class OrderItem(BaseModel):
    product_id: int
    quantity: int = Field(gt=0)

class OrderRequest(BaseModel):
    customer_id: int
    items: list[OrderItem]

class OrderResponse(BaseModel):
    order_id: int
    status: str

@app.on_event("startup")
async def startup():
    global pool
    pool = await asyncpg.create_pool(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD,
        min_size=1,
        max_size=10,
    )
    # Create tables if they don't exist
    async with pool.acquire() as conn:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                id SERIAL PRIMARY KEY,
                customer_id INT NOT NULL,
                created_at TIMESTAMP DEFAULT NOW()
            );
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS order_items (
                id SERIAL PRIMARY KEY,
                order_id INT REFERENCES orders(id) ON DELETE CASCADE,
                product_id INT NOT NULL,
                quantity INT NOT NULL
            );
        """)

@app.on_event("shutdown")
async def shutdown():
    if pool:
        await pool.close()

@app.post("/orders", response_model=OrderResponse)
async def create_order(order: OrderRequest):
    # Validate inventory for each item
    async with httpx.AsyncClient() as client:
        for item in order.items:
            resp = await client.post(
                f"{INVENTORY_API_URL}/check_stock",
                json={"product_id": item.product_id, "quantity": item.quantity},
                timeout=5.0,
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail=f"Inventory check failed for product {item.product_id}")
            data = resp.json()
            if not data.get("available"):
                raise HTTPException(status_code=400, detail=f"Insufficient stock for product {item.product_id}")

    # Persist order
    async with pool.acquire() as conn:
        async with conn.transaction():
            order_id = await conn.fetchval(
                "INSERT INTO orders (customer_id) VALUES ($1) RETURNING id",
                order.customer_id,
            )
            for item in order.items:
                await conn.execute(
                    """
                    INSERT INTO order_items (order_id, product_id, quantity)
                    VALUES ($