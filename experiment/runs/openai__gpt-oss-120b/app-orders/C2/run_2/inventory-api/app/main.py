import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, PositiveInt
import asyncpg

app = FastAPI()


class ReserveRequest(BaseModel):
    quantity: PositiveInt


# Database connection pool
@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(
        dsn=os.getenv("DATABASE_URL"),
        min_size=1,
        max_size=5,
    )
    async with app.state.db_pool.acquire() as conn:
        await conn.execute("SELECT 1")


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
            "SELECT id, name, stock FROM items WHERE id = $1", item_id
        )
    if not row:
        raise HTTPException(status_code=404, detail="Item not found")
    return dict(row)


@app.post("/items/{item_id}/reserve")
async def reserve_item(item_id: int, req: ReserveRequest):
    async with app.state.db_pool.acquire() as conn:
        async with conn.transaction():
            # Check current stock
            row = await conn.fetchrow(
                "SELECT stock FROM items WHERE id = $1 FOR UPDATE", item_id
            )
            if not row:
                raise HTTPException(status_code=404, detail="Item not found")
            if row["stock"] < req.quantity:
                raise HTTPException(status_code=400, detail="Insufficient stock")
            # Decrease stock
            await conn.execute(
                "UPDATE items SET stock = stock - $1 WHERE id = $2",
                req.quantity,
                item_id,
            )
    return {"message": "stock reserved"}
