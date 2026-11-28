"""FastAPI application entrypoint."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from redis.exceptions import RedisError
from sqlalchemy import text

import app.models  # noqa: F401  # registers ORM models on Base.metadata
from app import redis_client
from app.config import get_settings
from app.database import Base, dispose_engine, engine
from app.deps import RedisDep, SessionDep
from app.routers import auth as auth_router

settings = get_settings()
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    redis = redis_client.get_redis()
    try:
        await redis.ping()
    except RedisError as exc:
        logger.error("cannot reach redis at startup: %s", exc)
        raise RuntimeError("redis is required at startup") from exc

    if settings.auto_create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("database schema ensured")

    logger.info("auth-service ready (environment=%s)", settings.environment)
    try:
        yield
    finally:
        await redis_client.close_redis()
        await dispose_engine()


def create_app() -> FastAPI:
    docs_enabled = not settings.is_production
    application = FastAPI(
        title="Auth Service",
        version="1.0.0",
        summary="Registration, login and session management on PostgreSQL + Redis.",
        lifespan=lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    @application.exception_handler(RedisError)
    async def _redis_unavailable(_request: Request, _exc: RedisError) -> JSONResponse:
        logger.exception("session store unavailable")
        return JSONResponse(
            status_code=503, content={"detail": "session store unavailable"}
        )

    application.include_router(auth_router.router)

    @application.get("/healthz", tags=["ops"], summary="Liveness probe")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/readyz", tags=["ops"], summary="Readiness probe")
    async def readyz(session: SessionDep, redis: RedisDep) -> dict[str, str]:
        await session.execute(text("SELECT 1"))
        await redis.ping()
        return {"status": "ready"}

    return application


app = create_app()
