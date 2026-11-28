import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text

from app import cache
from app.config import get_settings
from app.database import Base, engine
from app.routes import router as auth_router

settings = get_settings()
logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # NOTE: create_all is convenient for bootstrapping. In production, run
    # Alembic migrations as a separate Job instead, to avoid races between replicas.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await cache.redis_client.ping()
    yield
    await cache.close()
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.include_router(auth_router)


@app.exception_handler(RedisError)
async def redis_error_handler(request: Request, exc: RedisError) -> JSONResponse:
    logging.getLogger(__name__).error("redis error: %s", exc)
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "Session store unavailable"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz() -> dict:
    """Readiness: dependencies are reachable."""
    try:
        await cache.redis_client.ping()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"dependency unavailable: {type(exc).__name__}",
        )
    return {"status": "ready"}
