import logging
import time
from collections import Counter
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from .config import settings
from .db import Base, SessionLocal, engine, get_db
from .models import InventoryItem, Reservation
from .schemas import ItemOut, ItemUpsert, ReservationIn, ReservationLineOut, ReservationOut

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")

RESERVED = "RESERVED"
RELEASED = "RELEASED"

SEED_ITEMS = [
    {"sku": "WIDGET-001", "name": "Blue Widget", "unit_price_cents": 1999, "quantity_available": 100},
    {"sku": "GADGET-002", "name": "Deluxe Gadget", "unit_price_cents": 4999, "quantity_available": 25},
    {"sku": "GIZMO-003", "name": "Mini Gizmo", "unit_price_cents": 750, "quantity_available": 500},
]


def init_db(retries: int = 30, delay_seconds: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting up."""
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except OperationalError as exc:
            log.warning("database not ready (attempt %d/%d): %s", attempt, retries, exc.orig)
            time.sleep(delay_seconds)
    raise RuntimeError("database unavailable after retries")


def seed_demo_data() -> None:
    with SessionLocal() as db:
        for row in SEED_ITEMS:
            if db.get(InventoryItem, row["sku"]) is None:
                db.add(InventoryItem(**row))
        db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if settings.seed_demo_data:
        seed_demo_data()
    yield


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _reservation_out(order_id: str, status: str, lines: list[dict]) -> ReservationOut:
    return ReservationOut(
        order_id=order_id,
        status=status,
        lines=[ReservationLineOut(**line) for line in lines],
    )


def _existing_reservation_response(existing: Reservation, response: Response) -> ReservationOut:
    """Idempotent replay: same order_id returns the existing reservation."""
    if existing.status != RESERVED:
        raise HTTPException(status_code=409, detail="Reservation for this order was already released")
    response.status_code = 200
    return _reservation_out(existing.order_id, existing.status, existing.lines)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.get("/items", response_model=list[ItemOut])
def list_items(db: Session = Depends(get_db)):
    return db.scalars(select(InventoryItem).order_by(InventoryItem.sku)).all()


@app.get("/items/{sku}", response_model=ItemOut)
def get_item(sku: str, db: Session = Depends(get_db)):
    item = db.get(InventoryItem, sku)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Unknown SKU: {sku}")
    return item


@app.put("/items/{sku}", response_model=ItemOut)
def upsert_item(sku: str, body: ItemUpsert, db: Session = Depends(get_db)):
    item = db.get(InventoryItem, sku)
    if item is None:
        item = InventoryItem(sku=sku, **body.model_dump())
        db.add(item)
    else:
        for field, value in body.model_dump().items():
            setattr(item, field, value)
    db.commit()
    db.refresh(item)
    return item


@app.post(
    "/reservations",
    response_model=ReservationOut,
    status_code=201,
    responses={200: {"description": "Reservation already existed (idempotent replay)"},
               404: {"description": "Unknown SKU"},
               409: {"description": "Insufficient stock"}},
)
def create_reservation(body: ReservationIn, response: Response, db: Session = Depends(get_db)):
    existing = db.get(Reservation, body.order_id)
    if existing is not None:
        return _existing_reservation_response(existing, response)

    # Aggregate duplicate SKUs and lock rows in sorted order to avoid deadlocks.
    requested: Counter[str] = Counter()
    for line in body.items:
        requested[line.sku] += line.quantity

    try:
        items: dict[str, InventoryItem] = {}
        for sku in sorted(requested):
            item = db.execute(
                select(InventoryItem).where(InventoryItem.sku == sku).with_for_update()
            ).scalar_one_or_none()
            if item is None:
                raise HTTPException(status_code=404, detail=f"Unknown SKU: {sku}")
            if item.quantity_available < requested[sku]:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Insufficient stock for {sku}: requested {requested[sku]}, "
                        f"available {item.quantity_available}"
                    ),
                )
            items[sku] = item

        lines = []
        for sku, qty in sorted(requested.items()):
            items[sku].quantity_available -= qty
            lines.append({"sku": sku, "quantity": qty, "unit_price_cents": items[sku].unit_price_cents})

        db.add(Reservation(order_id=body.order_id, status=RESERVED, lines=lines))
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError:
        # Another request inserted the same order_id concurrently.
        db.rollback()
        raced = db.get(Reservation, body.order_id)
        if raced is None:
            raise HTTPException(status_code=409, detail="Concurrent reservation conflict, retry")
        return _existing_reservation_response(raced, response)

    response.status_code = 201
    return _reservation_out(body.order_id, RESERVED, lines)


@app.post("/reservations/{order_id}/release", response_model=ReservationOut)
def release_reservation(order_id: str, db: Session = Depends(get_db)):
    try:
        reservation = db.execute(
            select(Reservation).where(Reservation.order_id == order_id).with_for_update()
        ).scalar_one_or_none()
        if reservation is None:
            raise HTTPException(status_code=404, detail="Reservation not found")
        if reservation.status == RELEASED:
            return _reservation_out(order_id, reservation.status, reservation.lines)

        for line in sorted(reservation.lines, key=lambda l: l["sku"]):
            item = db.execute(
                select(InventoryItem).where(InventoryItem.sku == line["sku"]).with_for_update()
            ).scalar_one()
            item.quantity_available += line["quantity"]

        reservation.status = RELEASED
        db.commit()
    except HTTPException:
        db.rollback()
        raise

    return _reservation_out(order_id, RELEASED, reservation.lines)
