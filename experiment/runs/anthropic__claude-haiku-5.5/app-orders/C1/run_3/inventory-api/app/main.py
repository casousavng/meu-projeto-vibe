from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import models, schemas
from app.database import Base, engine, get_db


@asynccontextmanager
async def lifespan(_: FastAPI):
    # For production, replace with Alembic migrations.
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


# ---------- Health ----------

@app.get("/healthz")
def liveness():
    return {"status": "ok"}


@app.get("/readyz")
def readiness(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


# ---------- Items ----------

@app.post("/items", response_model=schemas.ItemOut, status_code=201)
def upsert_item(body: schemas.ItemIn, db: Session = Depends(get_db)):
    item = db.get(models.Item, body.sku)
    if item is None:
        item = models.Item(
            sku=body.sku,
            name=body.name,
            quantity_available=body.quantity_available,
        )
        db.add(item)
    else:
        item.name = body.name
        item.quantity_available = body.quantity_available
    db.commit()
    db.refresh(item)
    return item


@app.get("/items/{sku}", response_model=schemas.ItemOut)
def get_item(sku: str, db: Session = Depends(get_db)):
    item = db.get(models.Item, sku)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    return item


# ---------- Reservations ----------

@app.post("/reservations", response_model=schemas.ReservationOut, status_code=201)
def reserve_stock(
    body: schemas.ReserveIn,
    response: Response,
    db: Session = Depends(get_db),
):
    """
    Atomically reserve stock for an order. Idempotent on order_id:
    replaying the same order_id returns the existing reservation with 200.
    """
    existing = db.scalar(
        select(models.Reservation).where(models.Reservation.order_id == body.order_id)
    )
    if existing is not None:
        if existing.status != "RESERVED":
            raise HTTPException(status_code=409, detail="reservation already released")
        response.status_code = 200
        return existing

    # Aggregate duplicate SKUs in the request.
    requested: dict[str, int] = {}
    for line in body.items:
        requested[line.sku] = requested.get(line.sku, 0) + line.quantity

    try:
        # Lock rows in a deterministic (sorted) order to avoid deadlocks.
        rows = db.execute(
            select(models.Item)
            .where(models.Item.sku.in_(list(requested)))
            .order_by(models.Item.sku)
            .with_for_update()
        ).scalars().all()
        by_sku = {row.sku: row for row in rows}

        missing = sorted(sku for sku in requested if sku not in by_sku)
        if missing:
            raise HTTPException(status_code=404, detail={"missing_skus": missing})

        shortages = [
            {"sku": sku, "requested": qty, "available": by_sku[sku].quantity_available}
            for sku, qty in requested.items()
            if by_sku[sku].quantity_available < qty
        ]
        if shortages:
            raise HTTPException(status_code=409, detail={"insufficient_stock": shortages})

        for sku, qty in requested.items():
            by_sku[sku].quantity_available -= qty

        reservation = models.Reservation(order_id=body.order_id, status="RESERVED")
        reservation.lines = [
            models.ReservationLine(sku=sku, quantity=qty) for sku, qty in requested.items()
        ]
        db.add(reservation)
        db.commit()
        db.refresh(reservation)
        return reservation

    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        # A concurrent request with the same order_id won the race.
        db.rollback()
        existing = db.scalar(
            select(models.Reservation).where(models.Reservation.order_id == body.order_id)
        )
        if existing is None:
            raise
        response.status_code = 200
        return existing


@app.post("/reservations/{order_id}/release", response_model=schemas.ReservationOut)
def release_stock(order_id: str, db: Session = Depends(get_db)):
    """Return reserved stock to inventory. Idempotent."""
    reservation = db.scalar(
        select(models.Reservation)
        .where(models.Reservation.order_id == order_id)
        .with_for_update()
    )
    if reservation is None:
        raise HTTPException(status_code=404, detail="reservation not found")
    if reservation.status == "RELEASED":
        return reservation

    skus = sorted({line.sku for line in reservation.lines})
    rows = db.execute(
        select(models.Item)
        .where(models.Item.sku.in_(skus))
        .order_by(models.Item.sku)
        .with_for_update()
    ).scalars().all()
    by_sku = {row.sku: row for row in rows}

    for line in reservation.lines:
        by_sku[line.sku].quantity_available += line.quantity

    reservation.status = "RELEASED"
    db.commit()
    db.refresh(reservation)
    return reservation
