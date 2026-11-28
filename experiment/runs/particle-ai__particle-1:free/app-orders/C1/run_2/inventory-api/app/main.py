import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .config import settings
from .db import engine, init_db
from .routers import health, inventory

logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("inventory-api")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    logger.info("inventory-api started")
    try:
        yield
    finally:
        await engine.dispose()


app = FastAPI(title="inventory-api", version="1.0.0", lifespan=lifespan)

app.include_router(health.router)
app.include_router(inventory.router)
