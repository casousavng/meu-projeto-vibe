from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List

from .database import get_db, init_db
from .models import Product
from .schemas import (
    ProductCreate, ProductRead, ProductUpdate,
    InventoryCheckRequest, InventoryCheckResponse, InventoryAdjustRequest
)
from .crud import (
    create_product, get_product, get_products, update_product,
    check_and_reserve_stock, release_stock
)

app = FastAPI(title="Inventory API", version="1.0.0")

@app.on_event("startup")
async def startup():
    await init_db()

# Product CRUD
@app.post("/products/", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_new_product(product_in: ProductCreate, db: AsyncSession = Depends(get_db)):
    product = await create_product(db, product_in)
    return product

@app.get("/products/{product_id}", response_model=ProductRead)
async def read_product(product_id: int, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

@app.get("/products/", response_model=List[ProductRead])
async def list_products(skip: int = 0, limit: int = 100, db: AsyncSession = Depends(get_db)):
    products = await get_products(db, skip=skip, limit=limit)
    return products

@app.patch("/products/{product_id}", response_model=ProductRead)
async def update_existing_product(product_id: int, product_in: ProductUpdate, db: AsyncSession = Depends(get_db)):
    product = await update_product(db, product_id, product_in)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product

# Inventory operations for orders-api
@app.post("/inventory/check", response_model=InventoryCheckResponse)
async def check_inventory(request: InventoryCheckRequest, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, request.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    available = product.stock_quantity >= request.quantity
    return InventoryCheckResponse(
        product_id=product.id,
        quantity=request.quantity,
        available=available,
        price_per_unit=float(product.price) if available else None
    )

@app.post("/inventory/reserve", status_code=status.HTTP_200_OK)
async def reserve_inventory(request: InventoryAdjustRequest, db: AsyncSession = Depends(get_db)):
    success = await check_and_reserve_stock(db, request.product_id, request.quantity)
    if not success:
        raise HTTPException(status_code=400, detail="Insufficient stock to reserve")
    return {"message": "Stock reserved successfully"}

@app.post("/inventory/release", status_code=status.HTTP_200_OK)
async def release_inventory(request: InventoryAdjustRequest, db: AsyncSession = Depends(get_db)):
    success = await release_stock(db, request.product_id, request.quantity)
    if not success:
        raise HTTPException(status_code=404, detail="Product not found")
    return {"message": "Stock released successfully"}

@app.get("/health")
async def health_check():
    return {"status": "ok"}
