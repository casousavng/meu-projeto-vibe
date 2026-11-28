from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import os
import asyncpg

app = FastAPI()


class ReserveRequest(BaseModel):
    item_id: int
    quantity: int


# Database connection pool
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        host=os.getenv("DB_HOST"),
        port=int(os.getenv("DB_PORT", 5432)),
        database=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        min_size=1,
        max_size=5,
    )
    async with app.state.db_pool.acquire() as conn:
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS inventory (
                item_id INTEGER PRIMARY KEY,
                stock INTEGER NOT NULL
            )
            """
        )
        # Insert a demo item if not present
        await conn.execute(
            """
            INSERT INTO inventory (item_id, stock)
            VALUES (1, 100)
            ON CONFLICT (item_id) DO NOTHING
            """
        )


@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/items/{item_id}")
async def get_item(item_id: int):
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT item_id, stock FROM inventory WHERE item_id = $1", item_id
        )
        if not row:
            raise HTTPException(status_code=404, detail="Item not found")
        return {"item_id": row["item_id"], "stock": row["stock"]}


@app.post("/reserve")
async def reserve_stock(req: ReserveRequest):
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            # Parameterized SELECT ... FOR UPDATE to lock the row
            row = await conn.fetchrow(
                "SELECT stock FROM inventory WHERE item_id = $1 FOR UPDATE",
                req.item_id,
            )
            if not row:
                raise HTTPException(status_code=404, detail="Item not found")
            if row["stock"] < req.quantity:
                raise HTTPException(status_code=400, detail="Insufficient stock")
            # Update stock
            await conn.execute(
                "UPDATE inventory SET stock = stock - $1 WHERE item_id = $2",
                req.quantity,
                req.item_id,
            )
    return {"status": "stock reserved"}
