import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from redis.asyncio import Redis
from sqlalchemy import text

from app import models  # noqa: F401  (ensure models are registered with Base)
from app.config import get_settings
from app.database import Base, SessionLocal, engine
from app.routers import auth

logging.basicConfig(level=get_settings().log_level)
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    # NOTE: create_all is convenient for bootstrapping. For production schema
    # evolution, replace with Alembic migrations run as a separate Job.
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    await redis.ping()
    app.state.redis = redis
    logger.info("auth-service started")

    try:
        yield
    finally:
        await redis.aclose()
        await engine.dispose()


app = FastAPI(title="Auth Service", version="1.0.0", lifespan=lifespan)
app.include_router(auth.router)


@app.get("/healthz", status_code=200)
async def liveness() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
async def readiness(response: Response) -> dict:
    checks = {"postgres": "ok", "redis": "ok"}
    try:
        async with SessionLocal() as session:
            await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        checks["postgres"] = "error"
    try:
        await app.state.redis.ping()
    except Exception:  # noqa: BLE001
        checks["redis"] = "error"

    if "error" in checks.values():
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if "error" not in checks.values() else "degraded", "checks": checks}
