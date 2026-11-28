from fastapi import FastAPI, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from .database import get_session, init_models
from .models import Product
from .schemas import ProductCreate, ProductRead

app = FastAPI(title="Product Service")

@app.on_event("startup")
async def startup():
    """Create database tables on startup."""
    await init_models()

@app.post("/products", response_model=ProductRead, status_code=status.HTTP_201_CREATED)
async def create_product(
    product_in: ProductCreate,
    db: AsyncSession = Depends(get_session),
):
    product = Product(**product_in.dict())
    db.add(product)
    await db.commit()
    await db.refresh(product)
    return product

@app.get("/products/{product_id}", response_model=ProductRead)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(get_session),
):
    result = await db.execute(select(Product).where(Product.id == product_id))
    product = result.scalar_one_or_none()
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product
