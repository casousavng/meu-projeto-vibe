import os
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Optional

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL


def build_database_url() -> URL:
    return URL.create(
        drivername="postgresql+psycopg",
        username=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        host=os.environ["DB_HOST"],
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.environ["DB_NAME"],
    )


engine = create_engine(
    build_database_url(),
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=0,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id BIGSERIAL PRIMARY KEY,
                    name VARCHAR(255) NOT NULL,
                    description TEXT,
                    price NUMERIC(12, 2) NOT NULL CHECK (price >= 0),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
    yield
    engine.dispose()


app = FastAPI(
    title="Products API",
    version="1.0.0",
    lifespan=lifespan,
)


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: Optional[str] = Field(default=None, max_length=5000)
    price: Decimal = Field(ge=0, max_digits=12, decimal_places=2)


class Product(ProductCreate):
    id: int


@app.get("/health", include_in_schema=False)
def health() -> dict[str, str]:
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=Product)
def get_product(product_id: int) -> Product:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT id, name, description, price
                FROM products
                WHERE id = :product_id
                """
            ),
            {"product_id": product_id},
        ).mappings().first()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Product not found",
        )

    return Product(**row)


@app.post(
    "/products",
    response_model=Product,
    status_code=status.HTTP_201_CREATED,
)
def create_product(product: ProductCreate) -> Product:
    with engine.begin() as connection:
        row = connection.execute(
            text(
                """
                INSERT INTO products (name, description, price)
                VALUES (:name, :description, :price)
                RETURNING id, name, description, price
                """
            ),
            {
                "name": product.name,
                "description": product.description,
                "price": product.price,
            },
        ).mappings().one()

    return Product(**row)
