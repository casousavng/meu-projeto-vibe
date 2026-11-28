import os
from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database, crud

app = FastAPI(title="Inventory API")

async def get_db() -> AsyncSession:
    async with database.async_session() as session:
        yield session

class StockDelta(BaseModel):
    delta: int  # positive to add stock, negative to subtract

@app.get("/items/{item_id}", response_model=schemas.ItemRead)
async def read_item(item_id: int, db: AsyncSession = Depends(get_db)):
    item = await crud.get_item(db, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return item

@app.patch("/items/{item_id}", response_model=schemas.ItemRead)
async def adjust_stock(item_id: int, payload: StockDelta, db: AsyncSession = Depends(get_db)):
    item = await crud.get_item(db, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    if item.stock + payload.delta < 0:
        raise HTTPException(status_code=400, detail="Insufficient stock")
    await crud.update_stock(db, item_id, payload.delta)
    await db.commit()
    item = await crud.get_item(db, item_id)
    return item
