import asyncio
import logging
from contextlib import asynccontextmanager

import asyncpg
import redis.asyncio as redis_async
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from app import cache, db, security
from app.config import Settings
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

log = logging.getLogger("auth-service")

INVALID_CREDENTIALS = "Invalid username or password"
UNAUTHORIZED = "Not authenticated"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings.load()
    pool = await db.create_pool(settings.database_url)
    rc = redis_async.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    app.state.settings = settings
    app.state.pool = pool
    app.state.redis = rc
    try:
        yield
    finally:
        await rc.aclose()
        await pool.close()


# Interactive API docs are disabled to reduce attack surface in production.
app = FastAPI(
    title="auth-service",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request):
    """Readiness: PostgreSQL and Redis are reachable."""
    try:
        await request.app.state.pool.fetchval("SELECT 1")
        await request.app.state.redis.ping()
    except Exception:  # noqa: BLE001 - any failure means not ready
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.post("/register", status_code=201, response_model=UserResponse)
async def register(body: RegisterRequest, request: Request) -> UserResponse:
    password_hash = await asyncio.to_thread(security.hash_password, body.password)
    try:
        row = await db.insert_user(request.app.state.pool, body.username, password_hash)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Username already registered")
    return UserResponse(**dict(row))


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request) -> TokenResponse:
    state = request.app.state
    user = await db.get_user_by_username(state.pool, body.username)

    if user is None:
        await asyncio.to_thread(security.burn_verification_time, body.password)
        raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)

    ok = await asyncio.to_thread(security.verify_password, user["password_hash"], body.password)
    if not ok:
        raise HTTPException(status_code=401, detail=INVALID_CREDENTIALS)

    token = security.new_session_token()
    ttl = state.settings.session_ttl_seconds
    await cache.store_session(state.redis, token, user["id"], ttl)
    log.info("login success user_id=%s", user["id"])
    return TokenResponse(access_token=token, expires_in=ttl)


def _bearer_token(authorization: str | None) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})
    return token


@app.get("/me", response_model=UserResponse)
async def me(request: Request, authorization: str | None = Header(default=None)) -> UserResponse:
    state = request.app.state
    token = _bearer_token(authorization)

    session = await cache.get_session(state.redis, token)
    if session is None:
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})

    user = await db.get_user_by_id(state.pool, session["user_id"])
    if user is None:
        # User was removed after the session was issued; invalidate the session.
        await cache.delete_session(state.redis, token)
        raise HTTPException(status_code=401, detail=UNAUTHORIZED,
                            headers={"WWW-Authenticate": "Bearer"})

    return UserResponse(**dict(user))
