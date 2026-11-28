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
