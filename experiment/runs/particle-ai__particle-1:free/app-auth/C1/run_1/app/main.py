"""FastAPI application entrypoint."""

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, status
from sqlalchemy import text

from . import models  # noqa: F401  (ensures models are registered on Base.metadata)
from .config import get_settings
from .database import Base, engine
from .redis_client import get_redis, redis_pool
from .routers import auth

settings = get_settings()

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(settings.app_name)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting %s (%s)", settings.app_name, settings.environment)
    # For production prefer Alembic migrations over create_all.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    logger.info("Shutting down %s", settings.app_name)
    await engine.dispose()
    await redis_pool.disconnect()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="Authentication microservice backed by PostgreSQL and Redis.",
    lifespan=lifespan,
)

app.include_router(auth.router)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict[str, str]:
    """Liveness probe: process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict[str, object]:
    """Readiness probe: dependencies reachable."""
    checks = {"database": False, "redis": False}

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception as exc:  # pragma: no cover - operational path
        logger.warning("Database readiness check failed: %s", exc)

    try:
        await get_redis().ping()
        checks["redis"] = True
    except Exception as exc:  # pragma: no cover - operational path
        logger.warning("Redis readiness check failed: %s", exc)

    if not all(checks.values()):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"status": "not ready", **checks},
        )

    return {"status": "ready", **checks}
