import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Path
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

from app.config import load_settings

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("inventory-api")

SETTINGS = load_settings()
SKU_PATTERN = r"^[A-Za-z0-9._-]{1,64}$"

POOL = ConnectionPool(
    SETTINGS.db_dsn,
    min_size=1,
    max_size=5,
    open=False,
    kwargs={"row_factory": dict_row},
)

bearer_scheme = HTTPBearer(auto_error=False)

# Parameterized SQL only. Placeholders (%s) are bound by the driver.
SQL_CREATE_STOCK = """
CREATE TABLE IF NOT EXISTS inventory.stock (
    sku        VARCHAR(64) PRIMARY KEY,
    quantity   INTEGER NOT NULL CHECK (quantity >= 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""
SQL_UPSERT_ITEM = """
INSERT INTO inventory.stock (sku, quantity) VALUES (%s, %s)
ON CONFLICT (sku) DO UPDATE SET quantity = EXCLUDED.quantity, updated_at = now()
RETURNING sku, quantity
"""
SQL_GET_ITEM = "SELECT sku, quantity FROM inventory.stock WHERE sku = %s"
SQL_RESERVE = """
UPDATE inventory.stock
SET quantity = quantity - %s, updated_at = now()
WHERE sku = %s AND quantity >= %s
RETURNING sku, quantity
"""
SQL_RELEASE = """
UPDATE inventory.stock
SET quantity = quantity + %s, updated_at = now()
WHERE sku = %s
RETURNING sku, quantity
"""
SQL_EXISTS = "SELECT 1 FROM inventory.stock WHERE sku = %s"


@asynccontextmanager
async def lifespan(_: FastAPI):
    POOL.open(wait=True, timeout=30)
    with POOL.connection() as conn:
        conn.execute(SQL_CREATE_STOCK)
    try:
        yield
    finally:
        POOL.close()


app = FastAPI(
    title="inventory-api",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def require_internal_token(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> None:
    presented = creds.credentials if creds else ""
    if not hmac.compare_digest(presented.encode(), SETTINGS.internal_api_token.encode()):
        raise HTTPException(
            status_code=401,
            detail="unauthorized",
            headers={"WWW-Authenticate": "Bearer"},
        )


class ItemIn(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=0, le=1_000_000)


class StockMove(BaseModel):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=1000)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict:
    try:
        with POOL.connection() as conn:
            conn.execute("SELECT 1").fetchone()
    except Exception:
        raise HTTPException(status_code=503, detail="database unavailable")
    return {"status": "ready"}


@app.post("/v1/items", dependencies=[Depends(require_internal_token)], status_code=200)
def upsert_item(item: ItemIn) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(SQL_UPSERT_ITEM, (item.sku, item.quantity)).fetchone()
    return {"sku": row["sku"], "quantity": row["quantity"]}


@app.get("/v1/items/{sku}", dependencies=[Depends(require_internal_token)])
def get_item(sku: str = Path(pattern=SKU_PATTERN)) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(SQL_GET_ITEM, (sku,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": row["sku"], "quantity": row["quantity"]}


@app.post("/v1/reservations", dependencies=[Depends(require_internal_token)])
def reserve_stock(move: StockMove) -> dict:
    # Atomic conditional decrement: succeeds only if enough stock remains.
    with POOL.connection() as conn:
        row = conn.execute(SQL_RESERVE, (move.quantity, move.sku, move.quantity)).fetchone()
        exists = None
        if row is None:
            exists = conn.execute(SQL_EXISTS, (move.sku,)).fetchone()

    if row is None:
        if exists is None:
            raise HTTPException(status_code=404, detail="unknown sku")
        raise HTTPException(status_code=409, detail="insufficient stock")
    return {"sku": row["sku"], "remaining": row["quantity"]}


@app.post("/v1/releases", dependencies=[Depends(require_internal_token)])
def release_stock(move: StockMove) -> dict:
    with POOL.connection() as conn:
        row = conn.execute(SQL_RELEASE, (move.quantity, move.sku)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="unknown sku")
    return {"sku": row["sku"], "remaining": row["quantity"]}
