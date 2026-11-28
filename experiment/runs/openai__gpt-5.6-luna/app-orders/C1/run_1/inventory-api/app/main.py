from fastapi import Depends, FastAPI, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import Product
from .schemas import (
    ProductCreate,
    ProductResponse,
    ReservationRequest,
)


app = FastAPI(title="Inventory API", version="1.0.0")


@app.on_event("startup")
def create_tables_and_seed() -> None:
    Base.metadata.create_all(bind=engine)

    db = next(get_db())
    try:
        existing = db.scalar(select(Product).where(Product.sku == "WIDGET-001"))
        if existing is None:
            db.add_all(
                [
                    Product(
                        sku="WIDGET-001",
                        name="Example Widget",
                        quantity=100,
                    ),
                    Product(
                        sku="GADGET-001",
                        name="Example Gadget",
                        quantity=50,
                    ),
                ]
            )
            db.commit()
    finally:
        db.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post(
    "/inventory/products",
    response_model=ProductResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
) -> Product:
    existing = db.scalar(select(Product).where(Product.sku == payload.sku))
    if existing is not None:
        raise HTTPException(status_code=409, detail="SKU already exists")

    product = Product(**payload.model_dump())
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


@app.get("/inventory/products", response_model=list[ProductResponse])
def list_products(db: Session = Depends(get_db)) -> list[Product]:
    return list(db.scalars(select(Product).order_by(Product.id)))


@app.post("/inventory/reserve")
def reserve_inventory(
    payload: ReservationRequest,
    db: Session = Depends(get_db),
) -> dict:
    requested: dict[str, int] = {}

    for item in payload.items:
        requested[item.sku] = requested.get(item.sku, 0) + item.quantity

    products: dict[str, Product] = {}

    for sku in requested:
        product = db.scalar(
            select(Product)
            .where(Product.sku == sku)
            .with_for_update()
        )
        if product is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Unknown SKU: {sku}",
            )

        if product.quantity < requested[sku]:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Insufficient inventory for SKU: {sku}",
            )

        products[sku] = product

    for sku, quantity in requested.items():
        products[sku].quantity -= quantity

    db.commit()

    return {
        "reserved": [
            {"sku": sku, "quantity": quantity}
            for sku, quantity in requested.items()
        ]
    }
