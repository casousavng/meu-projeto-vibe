from fastapi import FastAPI
from app.routers import orders, inventory

app = FastAPI(title="Orders API")

app.include_router(orders.router)
app.include_router(inventory.router)

@app.get("/health")
async def health():
    return {"status": "ok"}
