import logging
from collections import defaultdict
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .database import Base, engine, get_db
from .models import RELEASED, RESERVED, Product, Reservation
from .schemas import (
    ProductOut,
    ProductUpsert,
    ReservationLine,
    ReservationOut,
    ReservationRequest,
)

logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Creates tables if missing. For production, prefer migrations (e.g. Alembic).
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _reservation_out(r: Reservation) -> ReservationOut:
    return ReservationOut(
        reservation_id=r.id,
        status=r.status,
        items=[ReservationLine(**item) for item in r.items],
    )


# ---------- health ----------

@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- products ----------

@app.put("/products/{sku}", response_model=ProductOut)
def upsert_product(sku: str, body: ProductUpsert, db: Session = Depends(get_db)):
    product = db.get(Product, sku)
    if product is None:
        product = Product(sku=sku, name=body.name, quantity=body.quantity)
        db.add(product)
    else:
        product.name = body.name
        product.quantity = body.quantity
    db.commit()
    db.refresh(product)
    return product


@app.get("/products/{sku}", response_model=ProductOut)
def get_product(sku: str, db: Session = Depends(get_db)):
    product = db.get(Product, sku)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    return product


# ---------- reservations ----------

@app.post("/reservations", response_model=ReservationOut, status_code=201)
def create_reservation(
    body: ReservationRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Atomically reserves stock for all lines or none.
    Idempotent: replaying the same reservation_id returns the stored result (200).
    """
    existing = db.get(Reservation, body.reservation_id)
    if existing is not None:
        response.status_code = status.HTTP_200_OK
        return _reservation_out(existing)

    wanted: dict[str, int] = defaultdict(int)
    for line in body.items:
        wanted[line.sku] += line.quantity

    try:
        # Lock rows in sorted SKU order to avoid deadlocks between concurrent requests.
        for sku in sorted(wanted):
            product = db.execute(
                select(Product).where(Product.sku == sku).with_for_update()
            ).scalar_one_or_none()
            if product is None:
                raise HTTPException(status_code=404, detail=f"unknown sku: {sku}")
            if product.quantity < wanted[sku]:
                raise HTTPException(
                    status_code=409,
                    detail={
                        "sku": sku,
                        "requested": wanted[sku],
                        "available": product.quantity,
                    },
                )
            product.quantity -= wanted[sku]

        reservation = Reservation(
            id=body.reservation_id,
            status=RESERVED,
            items=[line.model_dump() for line in body.items],
        )
        db.add(reservation)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        # Lost a race with an identical reservation_id; return the winner's result.
        db.rollback()
        existing = db.get(Reservation, body.reservation_id)
        if existing is None:
            raise
        response.status_code = status.HTTP_200_OK
        return _reservation_out(existing)

    return _reservation_out(reservation)


@app.post("/reservations/{reservation_id}/release", response_model=ReservationOut)
def release_reservation(reservation_id: str, db: Session = Depends(get_db)):
    """Returns reserved stock to inventory. Idempotent."""
    try:
        reservation = db.execute(
            select(Reservation).where(Reservation.id == reservation_id).with_for_update()
        ).scalar_one_or_none()
        if reservation is None:
            raise HTTPException(status_code=404, detail="reservation not found")

        if reservation.status == RELEASED:
            db.rollback()
            return _reservation_out(reservation)

        for line in sorted(reservation.items, key=lambda i: i["sku"]):
            product = db.execute(
                select(Product).where(Product.sku == line["sku"]).with_for_update()
            ).scalar_one()
            product.quantity += line["quantity"]

        reservation.status = RELEASED
        db.commit()
    except HTTPException:
        db.rollback()
        raise

    return _reservation_out(reservation)
