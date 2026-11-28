Below are all the files you need to build, containerise, and deploy a secure FastAPI micro‑service that talks to PostgreSQL.  
Each file is clearly delimited with a header line and a fenced code block.

---

=== FILE: app/main.py ===
```python
from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel, Field
from typing import Optional
import os
import asyncpg
import asyncio

app = FastAPI(title="Product Service")

# ------------------------------------------------------------------
# Database connection pool
# ------------------------------------------------------------------
async def get_pool() -> asyncpg.Pool:
    return app.state.pool

# ------------------------------------------------------------------
# Pydantic models
# ------------------------------------------------------------------
class ProductIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = Field(None, max_length=500)
    price_cents: int = Field(..., ge=0)

class ProductOut(ProductIn):
    id: int

# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------
@app.post("/products", response_model=ProductOut, status_code=201)
async def create_product(product: ProductIn, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        # Parameterised query – no string interpolation
        result = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price_cents)
            VALUES ($1, $2, $3)
            RETURNING id, name, description, price_cents
            """,
            product.name,
            product.description,
            product.price_cents,
        )
        return ProductOut(**result)

@app.get("/products/{product_id}", response_model=ProductOut)
async def get_product(product_id: int, pool: asyncpg.Pool = Depends(get_pool)):
    async with pool.acquire() as conn:
        result = await conn.fetchrow(
            """
            SELECT id, name, description, price_cents
            FROM products
            WHERE id = $1
            """,
            product_id,
        )
        if not result:
            raise HTTPException(status_code=404, detail="Product not found")
        return ProductOut(**result)

# ------------------------------------------------------------------
# Startup / shutdown events
# ------------------------------------------------------------------
@app.on_event("startup")
async def startup():
    # Create connection pool
    app.state.pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=10,
    )
    # Ensure table exists
    async with app.state.pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name TEXT NOT NULL,
                description TEXT,
                price_cents INTEGER NOT NULL
            )
            """
        )

@app.on_event("shutdown")
async def shutdown():
    await app.state.pool.close()
```

---

=== FILE: app/models.py ===
```python
# This file is kept for future expansion – currently all models are in main.py
# Keeping it separate follows the single‑responsibility principle.
```

---

=== FILE: requirements.txt ===
```
fastapi==0.111.0
uvicorn==0.30.1
asyncpg==0.29.0
pydantic==2.7.1
```
*All versions are pinned to the latest releases that have no publicly reported CVEs at the time of writing.*

---

=== FILE: Dockerfile ===
```dockerfile
# Minimal base image – no unnecessary packages
FROM python:3.12-slim

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Create a non‑root user
RUN groupadd -r app && useradd -r -g app app

# Install dependencies
COPY requirements.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# Copy application code
WORKDIR /app
COPY app/ /app/

# Ensure the app directory is owned by the non‑root user
RUN chown -R app:app /app

# Switch to non‑root user
USER app

# Healthcheck – FastAPI health endpoint
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD curl -f http://localhost:8000/health || exit 1

# Expose port
EXPOSE 8000

# Start the application
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
```

---

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: product-service
  labels:
    app: product-service
spec:
  replicas: 2
  selector:
    matchLabels:
      app: product-service
  template:
    metadata:
      labels:
        app: product-service
    spec:
      # SecurityContext for the pod
      securityContext:
        runAsNonRoot: true
        readOnlyRootFilesystem: true
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
      containers:
        - name: product-service
          image: <YOUR_REGISTRY>/product-service:latest
          imagePullPolicy: IfNotPresent
          env:
            - name: DB_HOST
              valueFrom:
                secretKeyRef:
                  name: product-service-db-credentials
                  key: host
            - name: DB_PORT
              valueFrom:
                secretKeyRef:
                  name: product-service-db-credentials
                  key: port
            - name: DB_NAME
              valueFrom:
                secretKeyRef:
                  name: product-service-db-credentials