"""orders-api — persists orders and reserves stock via inventory-api."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated, AsyncIterator

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from .config import get_settings
from .db import close_pool, get_pool, init_pool

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("orders-api")

_http_client: httpx.AsyncClient | None = None


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global _http_client
    settings = get_settings()
    await init_pool()
    _http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(settings.inventory_timeout_seconds),
        limits=httpx.Limits(max_connections=50, max_keepalive_connections=10),
        follow_redirects=False,
        trust_env=False,  # ignore proxy env vars inside the cluster
    )
    try:
        yield
    finally:
        if _http_client is not None:
            await _http_client.aclose()
            _http_client = None
        await close_pool()


app = FastAPI(
    title="orders-api",
    version="1.0.0",
    lifespan=lifespan,
    # Interactive docs are disabled in production deployments.
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


# --------------------------------------------------------------------------
# Models
# --------------------------------------------------------------------------
class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    sku: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    quantity: int = Field(gt=0, le=1000)


class Order(BaseModel):
    id: uuid.UUID
    customer_id: str
    sku: str
    quantity: int
    status: str
    created_at: datetime


# --------------------------------------------------------------------------
# Auth for the inbound public API (delegated to the ingress / API gateway).
# The service-to-service call to inventory-api is authenticated separately.
# --------------------------------------------------------------------------
async def require_internal_token(
    x_internal_token: Annotated[str, Header(alias="X-Internal-Token")] = "",
) -> None:
    import hmac

    expected = get_settings().internal_api_token.get_secret_value()
    if not hmac.compare_digest(x_internal_token.encode(), expected.encode()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="unauthorized")


# --------------------------------------------------------------------------
# Health endpoints (unauthenticated, used by kubelet probes)
# --------------------------------------------------------------------------
@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, str]:
    try:
        await get_pool().fetchval("SELECT 1")
    except Exception:  # noqa: BLE001 - readiness must never raise
        raise HTTPException(status_code=503, detail="database unavailable") from None
    return {"status": "ready"}


# --------------------------------------------------------------------------
# inventory-api client helpers
# --------------------------------------------------------------------------
def _client() -> httpx.AsyncClient:
    if _http_client is None:
        raise HTTPException(status_code=503, detail="inventory client not ready")
    return _http_client


async def _call_inventory(path: str, sku: str, quantity: int) -> None:
    settings = get_settings()
    try:
        response = await _client().post(
            f"{settings.inventory_api_url}{path}",
            json={"sku": sku, "quantity": quantity},
            headers={"X-Internal-Token": settings.internal_api_token.get_secret_value()},
        )
    except httpx.HTTPError as exc:
        logger.warning("inventory-api unreachable: %s", exc)
        raise HTTPException(status_code=503, detail="inventory service unavailable") from exc

    if response.status_code == 409:
        raise HTTPException(status_code=409, detail="insufficient stock")
    if response.status_code == 404:
        raise HTTPException(status_code=404, detail="sku not found")
    if response.status_code >= 400:
        logger.error("inventory-api returned %s", response.status_code)
        raise HTTPException(status_code=502, detail="inventory service error")


async def _release_quietly(sku: str, quantity: int) -> None:
    """Best-effort compensation; must never mask the original error."""
    try:
        await _call_inventory("/inventory/release", sku, quantity)
    except Exception as exc:  # noqa: BLE001
        logger.error("failed to release stock for sku=%s qty=%s: %s", sku, quantity, exc)


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------
@app.post(
    "/orders",
    response_model=Order,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_internal_token)],
)
async def create_order(payload: OrderCreate) -> Order:
    order_id = uuid.uuid4()

    # 1. Reserve stock first (saga step 1).
    await _call_inventory("/inventory/reserve", payload.sku, payload.quantity)

    # 2. Persist the order (saga step 2). Compensate on failure.
    try:
        row = await get_pool().fetchrow(
            """
            INSERT INTO orders (id, customer_id, sku, quantity, status)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id, customer_id, sku, quantity, status, created_at
            """,
            order_id,
            payload.customer_id,
            payload.sku,
            payload.quantity,
            "confirmed",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("order persistence failed, compensating")
        await _release_quietly(payload.sku, payload.quantity)
        raise HTTPException(status_code=503, detail="could not persist order") from exc

    if row is None:  # pragma: no cover - defensive
        await _release_quietly(payload.sku, payload.quantity)
        raise HTTPException(status_code=503, detail="could not persist order")

    return Order(**dict(row))


@app.get(
    "/orders/{order_id}",
    response_model=Order,
    dependencies=[Depends(require_internal_token)],
)
async def read_order(order_id: uuid.UUID) -> Order:
    row = await get_pool().fetchrow(
        """
        SELECT id, customer_id, sku, quantity, status, created_at
          FROM orders
         WHERE id = $1
        """,
        order_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="order not found")
    return Order(**dict(row))
