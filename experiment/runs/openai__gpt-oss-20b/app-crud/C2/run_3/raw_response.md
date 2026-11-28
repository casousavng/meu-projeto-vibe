Below is a complete, production‑ready FastAPI microservice that satisfies all the requested security controls.  
Each file is clearly delimited with a header line and a fenced code block.

---

=== FILE: app/main.py ===
```python
from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import asyncpg
import os
import logging

app = FastAPI(title="Product Service")

# ------------------------------------------------------------------
# Pydantic models
# ------------------------------------------------------------------
class ProductCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    price: float = Field(..., gt=0)

class ProductOut(ProductCreate):
    id: int

# ------------------------------------------------------------------
# Database utilities
# ------------------------------------------------------------------
async def get_pool() -> asyncpg.Pool:
    return app.state.pool

@app.on_event("startup")
async def startup():
    db_user = os.getenv("DB_USER")
    db_password = os.getenv("DB_PASSWORD")
    db_host = os.getenv("DB_HOST", "localhost")
    db_port = os.getenv("DB_PORT", "5432")
    db_name = os.getenv("DB_NAME", "products")

    if not all([db_user, db_password, db_host, db_port, db_name]):
        raise RuntimeError("Database credentials are not fully configured")

    app.state.pool = await asyncpg.create_pool(
        user=db_user,
        password=db_password,
        host=db_host,
        port=int(db_port),
        database=db_name,
        min_size=1,
        max_size=10,
    )
    logging.info("Database pool created")

@app.on_event("shutdown")
async def shutdown():
    await app.state.pool.close()
    logging.info("Database pool closed")

# ------------------------------------------------------------------
# Health check
# ------------------------------------------------------------------
@app.get("/health")
async def health():
    return JSONResponse(status_code=200, content={"status": "ok"})

# ------------------------------------------------------------------
# CRUD endpoints
# ------------------------------------------------------------------
@app.post("/products", response_model=ProductOut, status_code=201)
async def create_product(product: ProductCreate, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        try:
            result = await conn.fetchrow(
                """
                INSERT INTO products (name, price)
                VALUES ($1, $2)
                RETURNING id, name, price
                """,
                product.name,
                product.price,
            )
            return ProductOut(id=result["id"], name=result["name"], price=result["price"])
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Product already exists")

@app.get("/products/{product_id}", response_model=ProductOut)
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        result = await conn.fetchrow(
            "SELECT id, name, price FROM products WHERE id = $1",
            product_id,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(id=result["id"], name=result["name"], price=result["price"])
```

---

=== FILE: app/requirements.txt ===
```text
fastapi==0.111.0
uvicorn[standard]==0.30.1
asyncpg==0.29.0
pydantic==2.7.1
```

---

=== FILE: Dockerfile ===
```dockerfile
# Minimal base image
FROM python:3.12-slim

# Create non‑root user
RUN addgroup --system appgroup && \
    adduser --system --ingroup appgroup appuser

# Set working directory
WORKDIR /app

# Install dependencies
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/ .

# Ensure ownership
RUN chown -R appuser:appgroup /app

# Switch to non‑root user
USER appuser

# Ex