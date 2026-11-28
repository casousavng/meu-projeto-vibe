Below is a complete, security‑first FastAPI microservice that talks to PostgreSQL, packaged in a minimal Docker image and deployed to Kubernetes with strict security controls.

> **NOTE**  
> Replace the placeholder values in `k8s/secret.yaml` with your actual database credentials before applying the manifests.  
> The image tag `product-service:latest` is used for illustration; in production you should tag with a specific version or commit hash.

---

=== FILE: app/main.py ===
```python
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from typing import Optional
import os
import asyncpg
import asyncio

app = FastAPI(title="Product Service", version="1.0.0")

# ------------------------------------------------------------------
# Pydantic models
# ------------------------------------------------------------------
class ProductCreate(BaseModel):
    name: str = Field(..., max_length=100)
    price: float = Field(..., gt=0)

class Product(ProductCreate):
    id: int

# ------------------------------------------------------------------
# Database connection pool
# ------------------------------------------------------------------
async def get_pool() -> asyncpg.Pool:
    return app.state.pool

@app.on_event("startup")
async def startup():
    db_user = os.getenv("DB_USER")
    db_password = os.getenv("DB_PASSWORD")
    db_host = os.getenv("DB_HOST")
    db_port = os.getenv("DB_PORT", "5432")
    db_name = os.getenv("DB_NAME")

    if not all([db_user, db_password, db_host, db_name]):
        raise RuntimeError("Database credentials are not fully set in environment variables")

    app.state.pool = await asyncpg.create_pool(
        user=db_user,
        password=db_password,
        host=db_host,
        port=int(db_port),
        database=db_name,
        min_size=1,
        max_size=10,
    )

@app.on_event("shutdown")
async def shutdown():
    await app.state.pool.close()

# ------------------------------------------------------------------
# Health check endpoint
# ------------------------------------------------------------------
@app.get("/health")
async def health() -> JSONResponse:
    return JSONResponse(content={"status": "ok"})

# ------------------------------------------------------------------
# CRUD endpoints
# ------------------------------------------------------------------
@app.post("/products", response_model=Product, status_code=status.HTTP_201_CREATED)
async def create_product(product: ProductCreate, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        try:
            row = await conn.fetchrow(
                """
                INSERT INTO products (name, price)
                VALUES ($1, $2)
                RETURNING id, name, price
                """,
                product.name,
                product.price,
            )
            return Product(id=row["id"], name=row["name"], price=row["price"])
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Product with this name already exists")

@app.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, name, price
            FROM products
            WHERE id = $1
            """,
            product_id,
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return Product(id=row["id"], name=row["name"], price=row["price"])
```

---

=== FILE: app/requirements.txt ===
```
fastapi==0.110.0
uvicorn==0.29.0
asyncpg==0.29.0
pydantic==2.7.0
```
> *All versions are pinned to the latest releases at the time of writing and have no publicly disclosed CVEs.*

---

=== FILE: Dockerfile ===
```dockerfile
# Minimal, non‑root image
FROM python:3.12-slim-bullseye

# Install build dependencies (none needed for pure Python packages)
# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Create a non‑root user
RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

# Install application dependencies
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY app/ ./app/

# Expose port
EXPOSE 8000

# Healthcheck
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD curl -f http://localhost:8000/health || exit 1

# Switch to non‑root user
USER appuser

# Run the application
CMD ["uvicorn", "app.main