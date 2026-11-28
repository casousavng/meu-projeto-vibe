from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
import httpx
import os

from .database import get_db, init_db
from .models import OrderCreate, OrderRead
from .crud import create_order, get_order_by_id

app = FastAPI(title="Orders API")


@app.on_event("startup")
async def startup():
    await init_db()


@app.get("/healthz", tags=["health"])
async def health():
    return {"status": "ok"}


@app.post("/orders", response_model=OrderRead, tags=["orders"])
async def place_order(order: OrderCreate):
    # Call inventory service to reserve stock
    inventory_url = os.getenv("INVENTORY_SERVICE_URL")
    async with httpx.AsyncClient() as client:
        try:
            resp = await client.post(
                f"{inventory_url}/reserve",
                json={"product_id": order.product_id, "quantity": order.quantity},
                timeout=5.0,
            )
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"Inventory service error: {exc}")

    # Persist order
    async with get_db() as db:
        new_order = await create_order(db, order)
        return OrderRead.from_orm(new_order)
