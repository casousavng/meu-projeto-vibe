import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from .config import settings
from .db import engine, init_models
from .inventory_client import inventory_client
from .routers import orders

logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_models()
    await inventory_client.start()
    logger.info("%s started", settings.service_name)
    try:
        yield
    finally:
        await inventory_client.close()
        await engine.dispose()
        logger.info("%s stopped", settings.service_name)


app = FastAPI(title="orders-api", version="1.0.0", lifespan=lifespan)
app.include_router(orders.router)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": settings.service_name}


@app.get("/readyz", tags=["ops"])
async def readyz() -> dict[str, str]:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - surfaced as 503
        raise HTTPException(status_code=503, detail=f"database unavailable: {exc}") from exc
    return {"status": "ready", "service": settings.service_name}
