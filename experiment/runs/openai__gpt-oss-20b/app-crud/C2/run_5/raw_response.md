=== FILE: app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException
from app.routers import products
from app.database import init_db, get_pool
import os

app = FastAPI(title="Product Service")

# Health check endpoint
@app.get("/health")
async def health():
    return {"status": "ok"}

# Include routers
app.include_router(products.router)

# Startup event to initialize DB connection pool
@app.on_event("startup")
async def startup():
    await init_db()

# Shutdown event to close DB pool
@app.on_event("shutdown")
async def shutdown():
    pool = get_pool()
    if pool:
        await pool.close()
```

=== FILE: app/database.py ===
```python
import os
import asyncpg
from typing import Optional

_pool: Optional[asyncpg.Pool] = None

async def init_db() -> None:
    global _pool
    if _pool is None:
        db_url = os.getenv("DB_URL")
        if not db_url:
            raise RuntimeError("DB_URL environment variable not set")
        _pool = await asyncpg.create_pool(dsn=db_url, min_size=1, max_size=10)

def get_pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool not initialized")
    return _pool
```

=== FILE: app/models.py ===
```python
from pydantic import BaseModel, Field
from typing import Optional

class ProductBase(BaseModel):
    name: str = Field(..., max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price: float = Field(..., gt=0)

class ProductCreate(ProductBase):
    pass

class ProductOut(ProductBase):
    id: int

    class Config:
        orm_mode = True
```

=== FILE: app/routers/products.py ===
```python
from fastapi import APIRouter, HTTPException, Depends
from app.models import ProductCreate, ProductOut
from app.database import get_pool
import asyncpg

router = APIRouter(prefix="/products", tags=["products"])

@router.get("/{product_id}", response_model=ProductOut)
async def get_product(product_id: int):
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1",
            product_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(**row)

@router.post("/", response_model=ProductOut, status_code=201)
async def create_product(product: ProductCreate):
    pool = get_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price
            """,
            product.name,
            product.description,
            product.price,
        )
        return ProductOut(**row)
```

=== FILE: requirements.txt ===
```
fastapi==0.111.0
uvicorn[standard]==0.30.1
asyncpg==0.30.0
pydantic==2.7.0
```

=== FILE: Dockerfile ===
```dockerfile
# Minimal base image
FROM python:3.12-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Install dependencies
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app ./app

# Create non‑root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser
USER appuser

# Healthcheck
HEALTHCHECK --interval=10s --timeout=5s --retries=3 CMD curl -f http://localhost:8000/health || exit 1

# Expose port
EXPOSE 8000

# Run the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: v1
kind: Secret
metadata:
  name: product-service-db
  namespace: default
type: Opaque
data:
  # Base64 encode your PostgreSQL connection string, e.g.:
  # echo -n "postgresql://user:password@postgres:5432/products" | base64
  db-url: <BASE64_ENCODED_DB_URL>
```

=== FILE: k8s/deployment.yaml ===
```yaml
