from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
import os

from .database import get_db, init_db
from .models import StockReserve, StockRead
from .crud import get_stock, reserve_stock

app = FastAPI(title="Inventory API")


@app.on_event("startup")
async def startup():
    await init_db()


@app.get("/healthz", tags=["health"])
async def health():
    return {"status": "ok"}


@app.get("/stock/{product_id}", response_model=StockRead, tags=["stock"])
async def read_stock(product_id: int):
    async with get_db() as conn:
        stock = await get_stock(conn, product_id)
        if stock is None:
            raise HTTPException(status_code=404, detail="Product not found")
        return StockRead(product_id=product_id, quantity=stock)


@app.post("/reserve", tags=["stock"])
async def reserve(item: StockReserve):
    async with get_db() as conn:
        success = await reserve_stock(conn, item.product_id, item.quantity)
        if not success:
            raise HTTPException(status_code=400, detail="Insufficient stock")
        return JSONResponse(content={"detail": "Stock reserved"})
