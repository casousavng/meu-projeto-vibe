import uvicorn
from fastapi import FastAPI, HTTPException, Depends
import httpx
from . import crud, schemas, config, database

app = FastAPI(title="Orders API")

@app.on_event("startup")
def startup_event():
    database.init_db()

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/orders", response_model=schemas.OrderResponse)
def create_order(order: schemas.OrderCreate):
    # Call inventory service to verify availability
    inventory_url = f"{config.settings.inventory_service_url}/inventory/{order.item_id}"
    try:
        resp = httpx.get(inventory_url, timeout=5.0)
        resp.raise_for_status()
        inventory = resp.json()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail="Inventory service unavailable") from exc

    if inventory["available"] < order.quantity:
        raise HTTPException(status_code=400, detail="Insufficient inventory")

    # Persist order
    order_record = crud.create_order(order)
    return schemas.OrderResponse(
        id=order_record[0],
        item_id=order_record[1],
        quantity=order_record[2],
        created_at=order_record[3].isoformat(),
    )

if __name__ == "__main__":
    uvicorn.run("orders_api.main:app", host="0.0.0.0", port=8000, reload=True)
