import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
import asyncpg

app = FastAPI(title="Inventory API")

class StockAdjust(BaseModel):
    product_id: int = Field(..., gt=0)
    quantity: int = Field(..., gt=0)

db_pool: asyncpg.Pool | None = None

@app.on_event("startup")
async def startup():
    global db_pool
    db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", "5432")),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        database=os.getenv("DB_NAME"),
        min_size=1,
        max_size=5,
    )

@app.on_event("shutdown")
async def shutdown():
    if db_pool:
        await db_pool.close()

@app.get("/inventory/{product_id}")
async def get_stock(product_id: int):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT quantity FROM inventory WHERE product_id = $1", product_id
        )
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return {"product_id": product_id, "quantity": row["quantity"]}

@app.post("/inventory/reserve")
async def reserve_stock(adjust: StockAdjust):
    async with db_pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT quantity FROM inventory WHERE product_id = $1 FOR UPDATE",
                adjust.product_id,
            )
            if row is None:
                raise HTTPException(status_code=404, detail="Product not found")
            if row["quantity"] < adjust.quantity:
                raise HTTPException(status_code=400, detail="Insufficient stock")
            await conn.execute(
                """
                UPDATE inventory
                SET quantity = quantity - $1
                WHERE product_id = $2
                """,
                adjust.quantity,
                adjust.product_id,
            )
    return {"status": "stock reserved"}
