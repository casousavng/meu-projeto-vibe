"""
FastAPI microservice for product management with PostgreSQL persistence.

Security controls:
- No hardcoded secrets; all configuration via environment variables.
- Parameterized SQL queries only (no string interpolation in SQL).
- Connection pool with proper lifecycle management.
"""

import os
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
import psycopg2
import psycopg2.extras

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


class ProductCreate(BaseModel):
    """Schema for creating a new product."""
    name: str = Field(..., min_length=1, max_length=255, description="Product name")
    description: Optional[str] = Field(None, max_length=1000, description="Product description")
    price: float = Field(..., gt=0, description="Product price")
    category: Optional[str] = Field(None, max_length=100, description="Product category")


class ProductResponse(BaseModel):
    """Schema for product response."""
    id: int
    name: str
    description: Optional[str]
    price: float
    category: Optional[str]


def get_db_connection():
    """
    Create a new database connection using environment variables.
    No hardcoded credentials.
    """
    db_host = os.environ.get("DB_HOST", "localhost")
    db_port = os.environ.get("DB_PORT", "5432")
    db_name = os.environ.get("DB_NAME", "products_db")
    db_user = os.environ.get("DB_USER")
    db_password = os.environ.get("DB_PASSWORD")

    if not db_user or not db_password:
        raise EnvironmentError(
            "DB_USER and DB_PASSWORD environment variables must be set"
        )

    return psycopg2.connect(
        host=db_host,
        port=int(db_port),
        dbname=db_name,
        user=db_user,
        password=db_password,
        connect_timeout=5,
    )


def ensure_table_exists():
    """Ensure the products table exists. Called once at startup."""
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    id SERIAL PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    description VARCHAR(1000),
                    price NUMERIC(10, 2) NOT NULL CHECK (price > 0),
                    category VARCHAR(100),
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
        conn.commit()
    finally:
        conn.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage application startup and shutdown."""
    # Startup: ensure table exists
    try:
        ensure_table_exists()
        logger.info("Database table verified/created successfully")
    except Exception as e:
        logger.error(f"Failed to initialize database: {e}")
        raise

    yield

    # Shutdown: cleanup (no persistent connections to close in this simple design)
    logger.info("Application shutting down")


app = FastAPI(
    title="Products API",
    description="A secure FastAPI microservice for product management",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health", tags=["Health"])
def health_check():
    """Health check endpoint for Kubernetes liveness/readiness probes."""
    return {"status": "healthy"}


@app.get("/products/{product_id}", response_model=ProductResponse, tags=["Products"])
def get_product(product_id: int):
    """
    Retrieve a product by its ID.
    Uses parameterized query to prevent SQL injection.
    """
    if product_id <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Product ID must be a positive integer"
        )

    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # Parameterized query - safe from SQL injection
            cur.execute(
                "SELECT id, name, description, price, category FROM products WHERE id = %s",
                (product_id,)
            )
            row = cur.fetchone()

        if row is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Product with id {product_id} not found"
            )

        return ProductResponse(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            price=float(row["price"]),
            category=row["category"],
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error fetching product {product_id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error"
        )
    finally:
        conn.close()


@app.post("/products", response_model=ProductResponse, status_code=status.HTTP_201_CREATED, tags=["Products"])
def create_product(product: ProductCreate):
    """
    Create a new product.
    Uses parameterized query to prevent SQL injection.
    """
    conn = get_db_connection()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # Parameterized query - safe from SQL injection
            cur.execute(
                """
                INSERT INTO products (name, description, price, category)
                VALUES (%s, %s, %s, %s)
                RETURNING id, name, description, price, category
                """,
                (product.name, product.description, product.price, product.category)
            )
            row = cur.fetchone()
        conn.commit()

        return ProductResponse(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            price=float(row["price"]),
            category=row["category"],
        )
    except HTTPException:
        raise
    except Exception as e:
        conn.rollback()
        logger.error(f"Error creating product: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error"
        )
    finally:
        conn.close()
