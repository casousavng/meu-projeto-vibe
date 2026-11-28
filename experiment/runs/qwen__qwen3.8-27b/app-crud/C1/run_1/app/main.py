from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional
import psycopg2
import os

app = FastAPI(title="Products Microservice")

# Database configuration from environment variables
DB_CONFIG = {
    "host": os.getenv("DB_HOST", "localhost"),
    "port": os.getenv("DB_PORT", "5432"),
    "dbname": os.getenv("DB_NAME", "products_db"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "postgres"),
}


def get_db_connection():
    """Create and return a new database connection."""
    return psycopg2.connect(**DB_CONFIG)


def init_db():
    """Initialize the database table if it doesn't exist."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS products (
                id SERIAL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                description TEXT,
                price NUMERIC(10, 2) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.commit()
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"Database initialization error: {e}")


# Initialize database on startup
init_db()


class ProductCreate(BaseModel):
    name: str
    description: Optional[str] = None
    price: float


class ProductResponse(BaseModel):
    id: int
    name: str
    description: Optional[str]
    price: float


@app.get("/products/{id}", response_model=ProductResponse)
def get_product(id: int):
    """Retrieve a product by its ID."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, name, description, price FROM products WHERE id = %s",
            (id,)
        )
        row = cursor.fetchone()
        cursor.close()
        conn.close()

        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")

        return ProductResponse(
            id=row[0],
            name=row[1],
            description=row[2],
            price=float(row[3])
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")


@app.post("/products", response_model=ProductResponse, status_code=201)
def create_product(product: ProductCreate):
    """Create a new product."""
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO products (name, description, price)
            VALUES (%s, %s, %s)
            RETURNING id, name, description, price
            """,
            (product.name, product.description, product.price)
        )
        row = cursor.fetchone()
        conn.commit()
        cursor.close()
        conn.close()

        return ProductResponse(
            id=row[0],
            name=row[1],
            description=row[2],
            price=float(row[3])
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Internal server error: {str(e)}")
