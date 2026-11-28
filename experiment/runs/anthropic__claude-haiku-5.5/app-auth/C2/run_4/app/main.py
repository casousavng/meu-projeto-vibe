import logging
from contextlib import asynccontextmanager

import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from app import cache, db, security
from app.config import get_settings
from app.schemas import LoginRequest, RegisterRequest, TokenOut, UserOut

log = logging.getLogger("auth-service")
bearer = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()  # raises if required secrets are missing

    engine = db.make_engine(settings.database_url.get_secret_value())
    await db.init_schema(engine)
    redis_client = cache.create_redis(settings.redis_url.get_secret_value())

    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = cache.SessionStore(redis_client)
    try:
        yield
    finally:
        await redis_client.aclose()
        await engine.dispose()


# Interactive docs are disabled to reduce attack surface in production.
app = FastAPI(
    title="Auth Service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: the process is up."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request):
    """Readiness: PostgreSQL and Redis are reachable."""
    try:
        async with request.app.state.engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        await request.app.state.sessions.ping()
    except (SQLAlchemyError, RedisError, OSError):
        log.warning("readiness check failed")
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}


@app.post("/register", response_model=UserOut, status_code=201)
async def register(body: RegisterRequest, request: Request) -> UserOut:
    password_hash = await run_in_threadpool(security.hash_password, body.password)
    try:
        user = await db.insert_user(
            request.app.state.engine, body.username, body.email, password_hash
        )
    except IntegrityError:
        raise HTTPException(
            status_code=409, detail="Username or email already registered"
        )
    return UserOut(**user)


@app.post("/login", response_model=TokenOut)
async def login(body: LoginRequest, request: Request) -> TokenOut:
    state = request.app.state
    user = await db.get_user_by_username(state.engine, body.username)

    stored_hash = user["password_hash"] if user else None
    ok = await run_in_threadpool(security.verify_password, stored_hash, body.password)
    if user is None or not ok:
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, jti = security.issue_token(user["id"], state.settings)
    ttl = state.settings.access_token_ttl_seconds
    await state.sessions.put(jti, user["id"], ttl)
    return TokenOut(access_token=token, expires_in=ttl)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized()

    state = request.app.state
    try:
        claims = security.decode_token(credentials.credentials, state.settings)
        user_id = int(claims["sub"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise _unauthorized()

    # Session must still exist in Redis (enables revocation / server-side expiry).
    cached_user_id = await state.sessions.get_user_id(claims["jti"])
    if cached_user_id is None or cached_user_id != user_id:
        raise _unauthorized()

    user = await db.get_user_by_id(state.engine, user_id)
    if user is None:
        raise _unauthorized()
    return user


@app.get("/me", response_model=UserOut)
async def me(user: dict = Depends(get_current_user)) -> UserOut:
    return UserOut(**user)
