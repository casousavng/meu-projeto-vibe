import logging
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.db import Base, engine, get_db
from app.inventory_client import InventoryClient
from app.models import Order, OrderStatus
from app.schemas import OrderCreate, OrderOut
from app.service import place_order

logger = logging.getLogger("orders-api")


def init_schema(retries: int = 30, delay: float = 2.0) -> None:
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
async def lifespan(app: FastAPI):
    init_schema()
    app.state.inventory = InventoryClient(
        base_url=settings.inventory_base_url,
        timeout=settings.inventory_timeout_seconds,
    )
    yield
    app.state.inventory.close()
    engine.dispose()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)


def get_inventory(request: Request) -> InventoryClient:
    return request.app.state.inventory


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


@app.post(
    "/v1/orders",
    response_model=OrderOut,
    status_code=status.HTTP_201_CREATED,
    responses={
        409: {"description": "Rejected: insufficient stock or unknown SKU", "model": OrderOut},
        503: {"description": "Inventory unavailable; order marked FAILED", "model": OrderOut},
    },
)
def create_order(
    payload: OrderCreate,
    db: Session = Depends(get_db),
    inventory: InventoryClient = Depends(get_inventory),
) -> JSONResponse:
    order = place_order(db, inventory, payload)

    if order.status == OrderStatus.CONFIRMED:
        code = status.HTTP_201_CREATED
    elif order.status == OrderStatus.REJECTED:
        code = status.HTTP_409_CONFLICT
    else:
        code = status.HTTP_503_SERVICE_UNAVAILABLE

    body = OrderOut.model_validate(order).model_dump(mode="json")
    return JSONResponse(status_code=code, content=body)


@app.get("/v1/orders/{order_id}", response_model=OrderOut)
def get_order(order_id: str, db: Session = Depends(get_db)) -> Order:
    import uuid

    try:
        parsed = uuid.UUID(order_id)
    except ValueError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "invalid order id")
    order = db.get(Order, parsed)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "order not found")
    return order


@app.get("/v1/orders", response_model=list[OrderOut])
def list_orders(limit: int = 50, db: Session = Depends(get_db)) -> list[Order]:
    limit = max(1, min(limit, 200))
    stmt = select(Order).order_by(Order.created_at.desc()).limit(limit)
    return list(db.scalars(stmt).all())
