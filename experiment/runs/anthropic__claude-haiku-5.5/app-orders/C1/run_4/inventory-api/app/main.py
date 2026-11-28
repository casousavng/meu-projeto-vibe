import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Response, status
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.db import Base, engine, get_db
from app.models import RESERVATION_ACTIVE, RESERVATION_RELEASED, Item, Reservation
from app.schemas import ItemCreate, ItemOut, ReservationCreate, ReservationOut

logger = logging.getLogger("inventory-api")


def init_schema(retries: int = 30, delay: float = 2.0) -> None:
    """Create tables, retrying while PostgreSQL is still starting."""
    for attempt in range(1, retries + 1):
        try:
            Base.metadata.create_all(bind=engine)
            return
        except SQLAlchemyError:
            if attempt == retries:
                raise
            logger.warning("database not ready (attempt %d/%d), retrying", attempt, retries)
            time.sleep(delay)


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_schema()
    yield
    engine.dispose()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)


def _ensure_same_request(existing: Reservation, payload: ReservationCreate) -> None:
    if existing.sku != payload.sku or existing.quantity != payload.quantity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "reservation_id already used with a different sku/quantity",
        )


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable") from exc
    return {"status": "ready"}


@app.post("/v1/items", status_code=status.HTTP_201_CREATED, response_model=ItemOut)
def create_item(payload: ItemCreate, db: Session = Depends(get_db)) -> Item:
    if db.get(Item, payload.sku) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"SKU {payload.sku} already exists")
    item = Item(sku=payload.sku, name=payload.name, quantity_available=payload.quantity)
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, f"SKU {payload.sku} already exists")
    db.refresh(item)
    return item


@app.get("/v1/items", response_model=list[ItemOut])
def list_items(db: Session = Depends(get_db)) -> list[Item]:
    return list(db.scalars(select(Item).order_by(Item.sku)).all())


@app.get("/v1/items/{sku}", response_model=ItemOut)
def get_item(sku: str, db: Session = Depends(get_db)) -> Item:
    item = db.get(Item, sku)
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown SKU {sku}")
    return item


@app.post("/v1/reservations", status_code=status.HTTP_201_CREATED, response_model=ReservationOut)
def reserve(
    payload: ReservationCreate,
    response: Response,
    db: Session = Depends(get_db),
) -> Reservation:
    """Reserve stock. Idempotent on reservation_id: a repeat returns 200 with the existing reservation."""
    existing = db.get(Reservation, payload.reservation_id)
    if existing is not None:
        _ensure_same_request(existing, payload)
        response.status_code = status.HTTP_200_OK
        return existing

    # Row lock serialises concurrent reservations for the same SKU.
    item = db.scalar(select(Item).where(Item.sku == payload.sku).with_for_update())
    if item is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown SKU {payload.sku}")
    if item.quantity_available < payload.quantity:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"insufficient stock for {payload.sku}: available={item.quantity_available}",
        )

    item.quantity_available -= payload.quantity
    reservation = Reservation(
        reservation_id=payload.reservation_id,
        sku=payload.sku,
        quantity=payload.quantity,
        status=RESERVATION_ACTIVE,
    )
    db.add(reservation)
    try:
        db.commit()
    except IntegrityError:
        # Lost a race with an identical concurrent request: return the winner's record.
        db.rollback()
        existing = db.get(Reservation, payload.reservation_id)
        if existing is None:
            raise
        _ensure_same_request(existing, payload)
        response.status_code = status.HTTP_200_OK
        return existing

    db.refresh(reservation)
    return reservation


@app.delete("/v1/reservations/{reservation_id}", status_code=status.HTTP_204_NO_CONTENT)
def release(reservation_id: str, db: Session = Depends(get_db)) -> Response:
    """Release a reservation and return stock. Idempotent."""
    reservation = db.scalar(
        select(Reservation).where(Reservation.reservation_id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "reservation not found")

    if reservation.status == RESERVATION_ACTIVE:
        item = db.scalar(select(Item).where(Item.sku == reservation.sku).with_for_update())
        if item is not None:
            item.quantity_available += reservation.quantity
        reservation.status = RESERVATION_RELEASED
        db.commit()
    else:
        db.rollback()

    return Response(status_code=status.HTTP_204_NO_CONTENT)
