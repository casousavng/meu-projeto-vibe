import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import models, schemas
from .database import Base, get_db, init_db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db(Base)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _aggregate(items: list[schemas.LineItem]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for item in items:
        totals[item.sku] = totals.get(item.sku, 0) + item.quantity
    return totals


def _lock_stock(db: Session, skus) -> dict[str, models.StockItem]:
    """Lock stock rows in a consistent (sorted) order to avoid deadlocks."""
    rows = db.scalars(
        select(models.StockItem)
        .where(models.StockItem.sku.in_(list(skus)))
        .order_by(models.StockItem.sku)
        .with_for_update()
    ).all()
    return {row.sku: row for row in rows}


@app.get("/livez")
def livez():
    return {"status": "alive"}


@app.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok"}


# ---- Stock administration -------------------------------------------------

@app.put("/items/{sku}", response_model=schemas.StockItemOut)
def upsert_item(sku: str, body: schemas.StockItemUpsert, db: Session = Depends(get_db)):
    item = db.get(models.StockItem, sku)
    if item is None:
        item = models.StockItem(sku=sku, name=body.name, quantity_available=body.quantity_available)
        db.add(item)
    else:
        item.name = body.name
        item.quantity_available = body.quantity_available
    db.commit()
    db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=schemas.StockItemOut)
def get_item(sku: str, db: Session = Depends(get_db)):
    item = db.get(models.StockItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return item


@app.get("/items", response_model=list[schemas.StockItemOut])
def list_items(limit: int = Query(100, ge=1, le=500), db: Session = Depends(get_db)):
    return db.scalars(select(models.StockItem).order_by(models.StockItem.sku).limit(limit)).all()


# ---- Reservations ---------------------------------------------------------

@app.post(
    "/reservations",
    response_model=schemas.ReservationOut,
    status_code=201,
    responses={
        200: {"description": "Reservation already exists (idempotent replay)"},
        409: {"description": "Insufficient stock"},
    },
)
def create_reservation(
    body: schemas.ReservationIn,
    response: Response,
    db: Session = Depends(get_db),
):
    existing = db.get(models.Reservation, body.reservation_id)
    if existing is not None:
        if existing.status == "RELEASED":
            raise HTTPException(status_code=409, detail="reservation already released")
        response.status_code = status.HTTP_200_OK
        return existing

    quantities = _aggregate(body.items)

    try:
        stock = _lock_stock(db, quantities.keys())

        shortages = []
        for sku, qty in sorted(quantities.items()):
            available = stock[sku].quantity_available if sku in stock else 0
            if available < qty:
                shortages.append({"sku": sku, "requested": qty, "available": available})

        if shortages:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail={"message": "insufficient stock", "shortages": shortages},
            )

        for sku, qty in quantities.items():
            stock[sku].quantity_available -= qty

        reservation = models.Reservation(
            reservation_id=body.reservation_id,
            status="ACTIVE",
            lines=[models.ReservationLine(sku=s, quantity=q) for s, q in quantities.items()],
        )
        db.add(reservation)
        db.commit()
    except IntegrityError:
        # A concurrent request with the same reservation_id won the race.
        db.rollback()
        existing = db.get(models.Reservation, body.reservation_id)
        if existing is None:
            raise
        response.status_code = status.HTTP_200_OK
        return existing

    db.refresh(reservation)
    return reservation


@app.get("/reservations/{reservation_id}", response_model=schemas.ReservationOut)
def get_reservation(reservation_id: uuid.UUID, db: Session = Depends(get_db)):
    reservation = db.get(models.Reservation, reservation_id)
    if reservation is None:
        raise HTTPException(status_code=404, detail="reservation not found")
    return reservation


@app.delete("/reservations/{reservation_id}", status_code=204)
def release_reservation(reservation_id: uuid.UUID, db: Session = Depends(get_db)):
    """Idempotent: releasing a missing or already-released reservation is a no-op."""
    reservation = db.get(models.Reservation, reservation_id, with_for_update=True)
    if reservation is None or reservation.status == "RELEASED":
        db.rollback()
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    quantities = _aggregate(
        [schemas.LineItem(sku=line.sku, quantity=line.quantity) for line in reservation.lines]
    )
    stock = _lock_stock(db, quantities.keys())
    for sku, qty in quantities.items():
        stock[sku].quantity_available += qty

    reservation.status = "RELEASED"
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
