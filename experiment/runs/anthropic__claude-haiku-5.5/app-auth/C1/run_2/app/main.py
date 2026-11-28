import logging
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app import models  # noqa: F401  (register models with metadata)
from app.config import get_settings
from app.database import Base, engine, get_db
from app.routes import router as auth_router

settings = get_settings()
logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.warning("create_all executed; use Alembic migrations in production")

    redis = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2)
    await redis.ping()
    app.state.redis = redis
    logger.info("Connected to Redis")

    yield

    await redis.aclose()
    await engine.dispose()


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan)
app.include_router(auth_router)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(db: AsyncSession = Depends(get_db)) -> dict:
    from app.deps import get_redis  # local import keeps module graph simple
    from fastapi import Request  # noqa: F401

    try:
        await db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "database unavailable")

    try:
        await app.state.redis.ping()
    except Exception:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "redis unavailable")

    return {"status": "ready"}
