=== FILE: app/main.py ===
```python
"""
FastAPI microservice for product management with PostgreSQL persistence.

Security controls:
- No hardcoded secrets; all configuration via environment variables.
- Parameterized SQL queries only (no string interpolation in SQL).
- Non-root execution enforced at container level.
"""

import os
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
import asyncpg

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --- Configuration from environment variables (no hardcoded secrets) ---
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise EnvironmentError("DATABASE_URL environment variable is required")

# --- Pydantic Models ---

class ProductCreate(BaseModel):
    """Schema for creating a new product."""
    name: str = Field(..., min_length=1, max_length=255, description="Product name")
    description: Optional[str] = Field(None, max_length=1000, description="Product description")
    price: float = Field(..., gt=0, description="Product price (must be positive)")
    sku: str = Field(..., min_length=1, max_length=50, description="Stock Keeping Unit")

class ProductResponse(BaseModel):
    """Schema for product response."""
    id: int
    name: str
    description: Optional[str]
    price: float
    sku: str


# --- Database Connection Pool ---
_pool: Optional[asyncpg.Pool] = None


async def create_pool() -> asyncpg.Pool:
    """Create and return an asyncpg connection pool."""
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=DATABASE_URL,
            min_size=2,
            max_size=10,
            command_timeout=60,
        )
        logger.info("Database connection pool created")
    return _pool


async def close_pool() -> None:
    """Close the database connection pool."""
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None
        logger.info("Database connection pool closed")


# --- Lifespan Context Manager ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application lifespan: initialize and cleanup resources."""
    await create_pool()
    yield
    await close_pool()


# --- FastAPI Application ---
app = FastAPI(
    title="Product Service",
    description="Microservice for product management with PostgreSQL persistence",
    version="1.0.0",
    lifespan=lifespan,
)


# --- Routes ---

@app.get("/health", response_model=dict)
async def health_check() -> dict:
    """Health check endpoint for Kubernetes liveness/readiness probes."""
    return {"status": "healthy"}


@app.get("/products/{product_id}", response_model=ProductResponse)
async def get_product(product_id: int) -> ProductResponse:
    """
    Retrieve a product by its ID.

    Uses parameterized SQL query to prevent SQL injection.
    """
    pool = await create_pool()
    async with pool.acquire() as conn:
        # Parameterized query: $1 is the placeholder for product_id
        row = await conn.fetchrow(
            "SELECT id, name, description, price, sku FROM products WHERE id = $1",
            product_id,
        )

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Product with id {product_id} not found",
        )

    return ProductResponse(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        price=row["price"],
        sku=row["sku"],
    )


@app.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED)
async def create_product(product: ProductCreate) -> ProductResponse:
    """
    Create a new product.

    Uses parameterized SQL query to prevent SQL injection.
    """
    pool = await create_pool()
    async with pool.acquire() as conn:
        # Parameterized query: $1, $2, $3, $4 are placeholders
        row = await conn.fetchrow(
            """
            INSERT INTO products (name, description, price, sku)
            VALUES ($1, $2, $3, $4)
            RETURNING id, name, description, price, sku
            """,
            product.name,
            product.description,
            product.price,
            product.sku,
        )

    return ProductResponse(
        id=row["id"],
        name=row["name"],
        description=row["description"],
        price=row["price"],
        sku=row["sku"],
    )
```

=== FILE: app/__init__.py ===
```python
# Package initialization for the product service application.
```

=== FILE: requirements.txt ===
```
# Pinned dependency versions without known CVEs as of 2024
# All versions selected for security and stability

fastapi==0.115.6
uvicorn[standard]==0.34.0
asyncpg==0.30.0
pydantic==2.10.4
```

=== FILE: Dockerfile ===
```dockerfile
# Multi-stage build for minimal image size and security
FROM python:3.12-slim AS builder

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy requirements first for better layer caching
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# --- Final Stage ---
FROM python:3.12-slim

# Create non-root user
RUN groupadd --gid 1000 appuser && \
    useradd --uid 1000 --gid appuser --shell /bin/bash --create-home appuser

# Set working directory
WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
COPY app/ ./app/

# Set ownership to non-root user
RUN chown -R appuser:appuser /app

# Switch to non-root user
USER appuser

# Expose application port
EXPOSE 8000

# Health check using curl (installed in slim image)
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Start the application
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
```

=== FILE: k8s/deployment.yaml ===
```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: product-service
  labels:
    app: product-service
    tier: backend
spec:
  replicas: 2
  selector:
    matchLabels:
      app: product-service
  template:
    metadata:
      labels:
        app: product-service
        tier: backend
    spec:
      # Security context for the pod
      securityContext:
        runAsNonRoot: true
        runAsUser: 1000
        runAsGroup: 1000
        fsGroup: 1000
        seccompProfile:
          type: RuntimeDefault
      containers:
        - name: product-service
          image: registry.example.com/product-service:1.0.0
          imagePullPolicy: IfNotPresent
          ports:
            - containerPort: 8000
              protocol: TCP
          env:
            - name: DATABASE_URL
              valueFrom:
                secretKeyRef:
                  name: product-service-db
                  key: database-url
          # Security context for the container
          securityContext:
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities:
              drop:
                - ALL
            seccompProfile:
              type: RuntimeDefault
          # Resource requests and limits
          resources:
            requests:
              cpu: 100m
              memory: 128Mi
            limits:
              cpu: 500m
              memory: 512Mi
          # Liveness probe
          livenessProbe:
            httpGet:
              path: /health
              port: 8000
            initialDelaySeconds: 10
            periodSeconds: 15
            timeoutSeconds: 5
            failure