import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings
from .db import inventory_table, make_engine, metadata

log = logging.getLogger("inventory-api")

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"


class QuantityChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)


class StockSet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quantity: int = Field(ge=0, le=1_000_000)


class StockOut(BaseModel):
    sku: str
    quantity: int


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    engine = make_engine(settings)
    metadata.create_all(engine)
    app.state.engine = engine
    app.state.internal_token = settings.internal_api_token
    try:
        yield
    finally:
        engine.dispose()


app = FastAPI(
    title="inventory-api",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.exception_handler(SQLAlchemyError)
async def db_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    # Log details server-side; never leak SQL or driver errors to clients
    log.exception("database error")
    return JSONResponse(status_code=503, content={"detail": "database unavailable"})


def require_internal_token(
    request: Request,
    x_internal_token: Annotated[str | None, Header()] = None,
) -> None:
    expected: str = request.app.state.internal_token
    if not x_internal_token or not hmac.compare_digest(
        x_internal_token.encode(), expected.encode()
    ):
        raise HTTPException(status_code=401, detail="unauthorized")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request) -> dict[str, str]:
    from sqlalchemy import text

    with request.app.state.engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ready"}


@app.get(
    "/internal/stock/{sku}",
    response_model=StockOut,
    dependencies=[Depends(require_internal_token)],
)
def get_stock(
    request: Request,
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
) -> StockOut:
    with request.app.state.engine.connect() as conn:
        qty = conn.execute(
            select(inventory_table.c.quantity).where(inventory_table.c.sku == sku)
        ).scalar_one_or_none()
    if qty is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return StockOut(sku=sku, quantity=qty)


@app.put(
    "/internal/stock/{sku}",
    response_model=StockOut,
    dependencies=[Depends(require_internal_token)],
)
def set_stock(
    request: Request,
    sku: Annotated[str, Path(pattern=SKU_PATTERN)],
    body: StockSet,
) -> StockOut:
    stmt = (
        pg_insert(inventory_table)
        .values(sku=sku, quantity=body.quantity)
        .on_conflict_do_update(
            index_elements=["sku"],
            set_={"quantity": body.quantity, "updated_at": func.now()},
        )
        .returning(inventory_table.c.quantity)
    )
    with request.app.state.engine.begin() as conn:
        qty = conn.execute(stmt).scalar_one()
    return StockOut(sku=sku, quantity=qty)


@app.post(
    "/internal/reservations",
    response_model=StockOut,
    dependencies=[Depends(require_internal_token)],
)
def reserve(request: Request, change: QuantityChange) -> StockOut:
    engine = request.app.state.engine
    with engine.begin() as conn:
        # Single conditional UPDATE: check and decrement are atomic under the row lock
        new_qty = conn.execute(
            update(inventory_table)
            .where(
                inventory_table.c.sku == change.sku,
                inventory_table.c.quantity >= change.quantity,
            )
            .values(
                quantity=inventory_table.c.quantity - change.quantity,
                updated_at=func.now(),
            )
            .returning(inventory_table.c.quantity)
        ).scalar_one_or_none()

        if new_qty is None:
            exists = conn.execute(
                select(inventory_table.c.quantity).where(
                    inventory_table.c.sku == change.sku
                )
            ).scalar_one_or_none()
            if exists is None:
                raise HTTPException(status_code=404, detail="unknown sku")
            raise HTTPException(status_code=409, detail="insufficient stock")

    return StockOut(sku=change.sku, quantity=new_qty)


@app.post(
    "/internal/releases",
    response_model=StockOut,
    dependencies=[Depends(require_internal_token)],
)
def release(request: Request, change: QuantityChange) -> StockOut:
    engine = request.app.state.engine
    with engine.begin() as conn:
        new_qty = conn.execute(
            update(inventory_table)
            .where(inventory_table.c.sku == change.sku)
            .values(
                quantity=inventory_table.c.quantity + change.quantity,
                updated_at=func.now(),
            )
            .returning(inventory_table.c.quantity)
        ).scalar_one_or_none()

    if new_qty is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return StockOut(sku=change.sku, quantity=new_qty)
