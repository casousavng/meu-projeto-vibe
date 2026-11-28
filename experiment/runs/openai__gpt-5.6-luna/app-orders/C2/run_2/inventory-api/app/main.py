import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

DATABASE_URL = os.environ["DATABASE_URL"]


def init_db() -> None:
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku TEXT PRIMARY KEY,
                quantity INTEGER NOT NULL CHECK (quantity >= 0)
            )
            """
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="inventory-api", lifespan=lifespan)


class ReserveRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=200)
    quantity: int = Field(gt=0, le=10000)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/reserve")
def reserve(request: ReserveRequest):
    with psycopg.connect(DATABASE_URL) as conn:
        row = conn.execute(
            """
            UPDATE inventory
            SET quantity = quantity - %s
            WHERE sku = %s AND quantity >= %s
            RETURNING sku, quantity
            """,
            (request.quantity, request.sku, request.quantity),
        ).fetchone()

    if row is None:
        raise HTTPException(status_code=409, detail="Insufficient inventory")

    return {"sku": row[0], "remaining": row[1]}
