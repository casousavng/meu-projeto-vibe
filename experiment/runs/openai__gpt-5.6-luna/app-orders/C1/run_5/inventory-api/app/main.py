import os
from contextlib import asynccontextmanager

import asyncpg
from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field


DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://app:app@localhost:5432/app",
)

db_pool: asyncpg.Pool | None = None


class ReservationItem(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    quantity: int = Field(gt=0, le=10000)


class ReserveRequest(BaseModel):
    items: list[ReservationItem] = Field(min_length=1)


class ReservedItem(BaseModel):
    sku: str
    quantity: int


class ReserveResponse(BaseModel):
    reserved: list[ReservedItem]


@asynccontextmanager
async def lifespan(app: FastAPI):
    global db_pool

    db_pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=10)

    async with db_pool.acquire() as connection:
        await connection.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                sku VARCHAR(100) PRIMARY KEY,
                quantity INTEGER NOT NULL CHECK (quantity >= 0)
            )
            """
        )

        await connection.executemany(
            """
            INSERT INTO inventory (sku, quantity)
            VALUES ($1, $2)
            ON CONFLICT (sku) DO NOTHING
            """,
            [
                ("SKU-RED", 100),
                ("SKU-BLUE", 50),
                ("SKU-GREEN", 25),
            ],
        )

    yield

    await db_pool.close()


app = FastAPI(
    title="Inventory API",
    version="1.0.0",
    lifespan=lifespan,
)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/inventory")
async def list_inventory():
    assert db_pool is not None

    async with db_pool.acquire() as connection:
        rows = await connection.fetch(
            """
            SELECT sku, quantity
            FROM inventory
            ORDER BY sku
            """
        )

    return [
        {"sku": row["sku"], "quantity": row["quantity"]}
        for row in rows
    ]


@app.post("/reserve", response_model=ReserveResponse)
async def reserve_inventory(request: ReserveRequest):
    assert db_pool is not None

    async with db_pool.acquire() as connection:
        async with connection.transaction():
            reserved: list[ReservedItem] = []

            for item in request.items:
                row = await connection.fetchrow(
                    """
                    SELECT sku, quantity
                    FROM inventory
                    WHERE sku = $1
                    FOR UPDATE
                    """,
                    item.sku,
                )

                if row is None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Unknown SKU: {item.sku}",
                    )

                if row["quantity"] < item.quantity:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=(
                            f"Insufficient inventory for {item.sku}. "
                            f"Available: {row['quantity']}, "
                            f"requested: {item.quantity}"
                        ),
                    )

                await connection.execute(
                    """
                    UPDATE inventory
                    SET quantity = quantity - $1
                    WHERE sku = $2
                    """,
                    item.quantity,
                    item.sku,
                )

                reserved.append(
                    ReservedItem(
                        sku=item.sku,
                        quantity=item.quantity,
                    )
                )

    return ReserveResponse(reserved=reserved)
