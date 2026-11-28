import uvicorn
from fastapi import FastAPI, HTTPException, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, schemas, crud, database

app = FastAPI(title="Product Service", version="0.1.0")


@app.on_event("startup")
async def on_startup():
    # Create tables if they don't exist
    async with database.engine.begin() as conn:
        await conn.run_sync(models.Base.metadata.create_all)


@app.get("/products/{product_id}", response_model=schemas.ProductRead)
async def read_product(
    product_id: int,
    db: AsyncSession = Depends(database.get_db),
):
    product = await crud.get_product(db, product_id)
    if not product:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


@app.post(
    "/products",
    response_model=schemas.ProductRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_product(
    product_in: schemas.ProductCreate,
    db: AsyncSession = Depends(database.get_db),
):
    product = await crud.create_product(db, product_in)
    return product


if __name__ == "__main__":
    uvicorn.run("app.main:app", host="0.0.0.0", port=80, reload=True)
