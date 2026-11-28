from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models
from .database import Base, engine, get_db
from .schemas import ProductCreate, ProductRead


@asynccontextmanager
async def lifespan(app: FastAPI):
    # NOTE: For production, prefer schema migrations (e.g. Alembic).
    Base.metadata.create_all(bind=engine)
    yield
    engine.dispose()


app = FastAPI(title="Products Service", version="1.0.0", lifespan=lifespan)


@app.get("/health", tags=["ops"])
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/products/{product_id}", response_model=ProductRead, tags=["products"])
def get_product(product_id: int, db: Session = Depends(get_db)):
    product = db.get(models.Product, product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    return product


@app.post(
    "/products",
    response_model=ProductRead,
    status_code=status.HTTP_201_CREATED,
    tags=["products"],
)
def create_product(
    payload: ProductCreate,
    response: Response,
    db: Session = Depends(get_db),
):
    product = models.Product(**payload.model_dump())
    db.add(product)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A product with this SKU already exists",
        )
    db.refresh(product)
    response.headers["Location"] = f"/products/{product.id}"
    return product
