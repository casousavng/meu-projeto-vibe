import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import settings
from .db import engine, init_db
from .inventory_client import InventoryClient
from .routers import health, orders

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("orders-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    app.state.inventory = InventoryClient(
        settings.inventory_api_url, settings.inventory_timeout_seconds
    )
    logger.info("orders-api started (inventory=%s)", settings.inventory_api_url)
    try:
        yield
    finally:
        await app.state.inventory.aclose()
        await engine.dispose()


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)

app.include_router(health.router)
app.include_router(orders.router, prefix="/orders", tags=["orders"])
