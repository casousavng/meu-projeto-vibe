from fastapi import FastAPI
from app.routers import products
import os

app = FastAPI(title="Product Service")

# Health endpoint
@app.get("/health")
async def health():
    return {"status": "ok"}

# Include product routes
app.include_router(products.router, prefix="/products")
