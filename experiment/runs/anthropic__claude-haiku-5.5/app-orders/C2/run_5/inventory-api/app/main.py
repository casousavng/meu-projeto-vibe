import hmac
from contextlib import asynccontextmanager
from typing import Annotated

import psycopg
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Path
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .config import get_settings
from .db import connect, init_schema

SKU_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
SkuPath = Annotated[str, Path(pattern=SKU_PATTERN)]


class StockSet(BaseModel):
    quantity: int = Field(ge=0, le=1_000_000)


class Movement(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(gt=0, le=100)


class StockOut(BaseModel):
    sku: str
    quantity: int


def require_internal_token(
    x_internal_token: Annotated[str | None, Header()] = None,
) -> None:
    expected = get_settings().internal_api_token.encode()
    provided = (x_internal_token or "").encode()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=401, detail="invalid or missing internal token")


# All queries below use bound parameters. Only static SQL strings are used.

def _get_stock(sku: str) -> tuple | None:
    with connect() as conn:
        return conn.execute(
            "SELECT sku, quantity FROM stock WHERE sku = %s", (sku,)
        ).fetchone()


def _set_stock(sku: str, quantity: int) -> tuple:
    with connect() as conn:
        return conn.execute(
            "INSERT INTO stock (sku, quantity) VALUES (%s, %s) "
            "ON CONFLICT (sku) DO UPDATE SET quantity = EXCLUDED.quantity "
            "RETURNING sku, quantity",
            (sku, quantity),
        ).fetchone()


def _reserve(sku: str, quantity: int) -> tuple[tuple | None, bool]:
    """Atomic conditional decrement. Returns (row, sku_exists)."""
    with connect() as conn:
        row = conn.execute(
            "UPDATE stock SET quantity = quantity - %s "
            "WHERE sku = %s AND quantity >= %s "
            "RETURNING sku, quantity",
            (quantity, sku, quantity),
        ).fetchone()
        if row is not None:
            return row, True
        exists = conn.execute(
            "SELECT 1 FROM stock WHERE sku = %s", (sku,)
        ).fetchone() is not None
        return None, exists


def _release(sku: str, quantity: int) -> tuple | None:
    with connect() as conn:
        return conn.execute(
            "UPDATE stock SET quantity = quantity + %s WHERE sku = %s "
            "RETURNING sku, quantity",
            (quantity, sku),
        ).fetchone()


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_settings()  # fail fast on missing configuration
    await run_in_threadpool(init_schema)
    yield


app = FastAPI(
    title="inventory-api",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

router = APIRouter(prefix="/v1", dependencies=[Depends(require_internal_token)])


@router.get("/items/{sku}", response_model=StockOut)
async def get_item(sku: SkuPath) -> StockOut:
    row = await run_in_threadpool(_get_stock, sku)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return StockOut(sku=row[0], quantity=row[1])


@router.put("/items/{sku}", response_model=StockOut)
async def set_item(sku: SkuPath, body: StockSet) -> StockOut:
    row = await run_in_threadpool(_set_stock, sku, body.quantity)
    return StockOut(sku=row[0], quantity=row[1])


@router.post("/reserve", response_model=StockOut)
async def reserve(body: Movement) -> StockOut:
    row, exists = await run_in_threadpool(_reserve, body.sku, body.quantity)
    if row is None:
        if not exists:
            raise HTTPException(status_code=404, detail="unknown sku")
        raise HTTPException(status_code=409, detail="insufficient stock")
    return StockOut(sku=row[0], quantity=row[1])


@router.post("/release", response_model=StockOut)
async def release(body: Movement) -> StockOut:
    row = await run_in_threadpool(_release, body.sku, body.quantity)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return StockOut(sku=row[0], quantity=row[1])


app.include_router(router)


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict:
    def _ping() -> None:
        with connect() as conn:
            conn.execute("SELECT 1").fetchone()

    try:
        await run_in_threadpool(_ping)
    except psycopg.Error:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}
