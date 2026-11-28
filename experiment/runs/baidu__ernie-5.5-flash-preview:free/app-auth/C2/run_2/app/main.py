"""FastAPI application factory and entry point."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError

from .config import get_settings
from .database import create_pool
from .redis_client import SessionStore
from .routers import auth

logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_key_material()  # fail fast on bad key material

    app.state.settings = settings
    app.state.db_pool = await create_pool(settings)
    app.state.redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=3,
        socket_timeout=3,
        health_check_interval=30,
        max_connections=20,
    )
    app.state.session_store = SessionStore(
        app.state.redis, refresh_ttl=settings.refresh_token_ttl_seconds
    )

    await app.state.redis.ping()
    logger.info("auth-service started (env=%s)", settings.app_env)

    try:
        yield
    finally:
        await app.state.redis.aclose()
        await app.state.db_pool.close()
        logger.info("auth-service stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    is_production = settings.app_env == "production"

    app = FastAPI(
        title="Auth Service",
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if is_production else "/docs",
        redoc_url=None,
        openapi_url=None if is_production else "/openapi.json",
    )

    # ------------------------------------------------------------ security headers
    @app.middleware("http")
    async def _hardening_headers(request: Request, call_next):
        request.state.request_id = uuid.uuid4().hex
        response = await call_next(request)

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Request-Id"] = request.state.request_id
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = (
                "max-age=63072000; includeSubDomains"
            )
        return response

    # ------------------------------------------------------------------- CORS
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["Authorization", "Content-Type"],
            max_age=600,
        )

    # -------------------------------------------------------- error handlers
    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(_: Request, __: RequestValidationError):
        # Never echo submitted values (they may contain passwords).
        return JSONResponse(
            status_code=422,
            content={"error": "validation_error", "detail": "request payload is invalid"},
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception):
        logger.exception("unhandled error path=%s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"error": "internal_error", "detail": "an unexpected error occurred"},
        )

    # ------------------------------------------------------------- health
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        checks: dict[str, str] = {}
        healthy = True

        try:
            async with request.app.state.db_pool.acquire() as conn:
                await conn.fetchval("SELECT 1")
            checks["postgres"] = "ok"
        except Exception:  # noqa: BLE001 - report, never leak details
            checks["postgres"] = "error"
            healthy = False

        try:
            await request.app.state.redis.ping()
            checks["redis"] = "ok"
        except RedisError:
            checks["redis"] = "error"
            healthy = False

        return JSONResponse(
            status_code=200 if healthy else 503,
            content={"status": "ok" if healthy else "degraded", "checks": checks},
        )

    app.include_router(auth.router)
    return app


app = create_app()
