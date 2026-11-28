import os
from typing import Optional

from fastapi import FastAPI, HTTPException, Depends
from pydantic import BaseModel, Field, PositiveInt, condecimal
from sqlalchemy import Column, Integer, String, Numeric, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import declarative_base, sessionmaker

# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------
DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@postgres:5432/postgres"
)

engine = create_async_engine(DATABASE_URL, echo=False, future=True)
AsyncSessionLocal = async_sessionmaker(bind=engine, expire_on_commit=False)

Base = declarative_base()


# ----------------------------------------------------------------------
# Database model
# ----------------------------------------------------------------------
class ProductModel(Base):
    __tablename__ = "products"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    description = Column(String(1024), nullable=True)
    price = Column(Numeric(10, 2), nullable=False)


# ----------------------------------------------------------------------
# Pydantic schemas
# ----------------------------------------------------------------------
class ProductBase(BaseModel):
    name: str = Field(..., max_length=255)
    description: Optional[str] = Field(None, max_length=1024)
    price: condecimal(max_digits=10, decimal_places=2, gt=0)


class ProductCreate(ProductBase):
    pass


class Product(ProductBase):
    id: PositiveInt

    class Config:
        orm_mode = True


# ----------------------------------------------------------------------
# Dependency
# ----------------------------------------------------------------------
async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        yield session


# ----------------------------------------------------------------------
# FastAPI app
# ----------------------------------------------------------------------
app = FastAPI(title="Product Service", version="0.1.0")


@app.on_event("startup")
async def on_startup():
    # Create tables if they don't exist
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ----------------------------------------------------------------------
# CRUD operations
# ----------------------------------------------------------------------
async def get_product(db: AsyncSession, product_id: int) -> Optional[ProductModel]:
    result = await db.execute(
        text("SELECT * FROM products WHERE id = :id").bindparams(id=product_id)
    )
    return result.first()._mapping if result.first() else None


async def create_product(db: AsyncSession, product: ProductCreate) -> ProductModel:
    db_product = ProductModel(**product.dict())
    db.add(db_product)
    await db.commit()
    await db.refresh(db_product)
    return db_product


# ----------------------------------------------------------------------
# API endpoints
# ----------------------------------------------------------------------
@app.get("/products/{product_id}", response_model=Product)
async def read_product(product_id: int, db: AsyncSession = Depends(get_db)):
    product = await get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    # Convert the row mapping to a ProductModel instance for Pydantic conversion
    product_obj = ProductModel(**product)
    return product_obj


@app.post("/products", response_model=Product, status_code=201)
async def create_new_product(product: ProductCreate, db: AsyncSession = Depends(get_db)):
    db_product = await create_product(db, product)
    return db_product
