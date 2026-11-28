import os
from contextlib import contextmanager
from typing import Iterator

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from psycopg.rows import dict_row

app = FastAPI(title="inventory-api")


def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Required environment variable is missing: {name}")
    return value


def db_connection() -> psycopg.Connection:
    return psycopg.connect(
        host=required_env("DB_HOST"),
        port=required_env("DB_PORT"),
        dbname=required_env("DB_NAME"),
        user=required_env("DB_USER"),
        password=required_env("DB_PASSWORD"),
        row_factory=dict_row,
    )


@contextmanager
def db() -> Iterator[psycopg.Connection]:
    connection = db_connection()
    try:
        yield connection
    finally:
        connection.close()


class ReservationRequest(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/reserve")
def reserve_stock(request: ReservationRequest) -> dict:
    try:
        with db() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    UPDATE inventory
                    SET available_quantity = available_quantity - %s,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE product_id = %s
                      AND available_quantity >= %s
                    RETURNING product_id, available_quantity
                    """,
                    (
                        request.quantity,
                        request.product_id,
                        request.quantity,
                    ),
                )
                result = cursor.fetchone()

                if result is None:
                    connection.rollback()
                    raise HTTPException(
                        status_code=409,
                        detail="Insufficient inventory or unknown product",
                    )

            connection.commit()
    except HTTPException:
        raise
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="Database unavailable") from exc

    return {
        "status": "reserved",
        "product_id": result["product_id"],
        "remaining_quantity": result["available_quantity"],
    }
