from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from . import models, schemas, database

app = FastAPI(title="Inventory API")

@app.on_event("startup")
async def on_startup():
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)

@app.post("/items", response_model=schemas.ItemRead, status_code=status.HTTP_201_CREATED)
async def create_item(
    item_in: schemas.ItemCreate,
    db: AsyncSession = Depends(database.get_db),
):
    new_item = models.Item(name=item_in.name, quantity=item_in.quantity)
    db.add(new_item)
    await db.commit()
    await db.refresh(new_item)
    return new_item

@app.get("/items/{item_id}", response_model=schemas.ItemRead)
async def read_item(
    item_id: int,
    db: AsyncSession = Depends(database.get_db),
):
    result = await db.get(models.Item, item_id)
    if not result:
        raise HTTPException(status_code=404, detail="Item not found")
    return result

@app.put("/items/{item_id}/adjust", response_model=schemas.ItemRead)
async def adjust_stock(
    item_id: int,
    adj: schemas.StockAdjustment,
    db: AsyncSession = Depends(database.get_db),
):
    item = await db.get(models.Item, item_id)
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    new_quantity = item.quantity + adj.delta
    if new_quantity < 0:
        raise HTTPException(
            status_code=400,
            detail="Resulting stock cannot be negative",
        )
    item.quantity = new_quantity
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item
