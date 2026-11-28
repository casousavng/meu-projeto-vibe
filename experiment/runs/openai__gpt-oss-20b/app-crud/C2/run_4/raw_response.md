=== FILE: app/main.py ===
```python
from fastapi import FastAPI
from app.routers import products
import os

app = FastAPI(title="Product Service")

# Health endpoint
@app.get("/health")
async def health():
    return {"status": "ok"}

# Include product routes
app.include_router(products.router, prefix="/products")
```

=== FILE: app/routers/__init__.py ===
```python
# This file intentionally left blank to make the routers package importable.
```

=== FILE: app/routers/products.py ===
```python
from fastapi import APIRouter, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional
import asyncpg
import os

router = APIRouter()

# Pydantic models
class ProductCreate(BaseModel):
    name: str = Field(..., max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price: float = Field(..., gt=0)

class ProductOut(ProductCreate):
    id: int

# Dependency to get a connection pool
async def get_pool() -> asyncpg.Pool:
    return await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 5432)),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=10,
    )

# GET /products/{id}
@router.get("/{id}", response_model=ProductOut)
async def get_product(id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, description, price FROM products WHERE id = $1", id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(**row)

# POST /products
@router.post("/", response_model=ProductOut, status_code=201)
async def create_product(product: ProductCreate, pool: asyncpg.Pool = Depends(get_pool)):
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
fastapi==0.110.0
uvicorn==0.29.0
asyncpg==0.29.0
pydantic==2.7.0
```

=== FILE: Dockerfile ===
```dockerfile
# Minimal base image
FROM python:3.12-slim

# Install dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Create non-root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Set working directory
WORKDIR /app

# Copy application code
COPY app /app

# Set environment variables (to be overridden by Kubernetes)
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Switch to non-root user
USER appuser

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD curl -f http://localhost/health || exit 1

# Expose port
EXPOSE 80

# Start the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "80"]
```

=== FILE: k8s/secret.yaml ===
```yaml
apiVersion: