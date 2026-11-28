import os
from contextlib import asynccontextmanager

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field


DATABASE_URL = os.environ["DATABASE_URL"]
INTERNAL_AUTH_TOKEN = os.environ["INTERNAL_AUTH_TOKEN"]


class Reservation(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


def initialize_database() -> None:
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku TEXT PRIMARY KEY,
                available INTEGER NOT NULL CHECK (available >= 0)
            )
            """
        )


def authorize(x_internal_auth: str | None = Header(default=None)) -> None:
    if not x_internal_auth or x_internal_auth != INTERNAL_AUTH_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    yield


app = FastAPI(title="inventory-api", lifespan=lifespan)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.post("/reserve", dependencies=[Depends(authorize)])
def reserve(request: Reservation):
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT available FROM inventory WHERE sku = %s FOR UPDATE",
                (request.sku,),
            )
            row = cursor.fetchone()

            if row is None or row[0] < request.quantity:
                raise HTTPException(status_code=409, detail="Insufficient inventory")

            cursor.execute(
                """
                UPDATE inventory
                SET available = available - %s
                WHERE sku = %s
                RETURNING sku, available
                """,
                (request.quantity, request.sku),
            )
            updated = cursor.fetchone()

    return {"sku": updated[0], "available": updated[1]}
