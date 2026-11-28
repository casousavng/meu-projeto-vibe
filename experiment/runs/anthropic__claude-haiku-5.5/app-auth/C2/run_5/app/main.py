import logging
from contextlib import asynccontextmanager
from typing import Annotated

import asyncpg
import jwt
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.exceptions import RedisError
from starlette.concurrency import run_in_threadpool

from app import cache, db, security
from app.config import Settings, load_settings
from app.schemas import HealthResponse, LoginRequest, RegisterRequest, TokenResponse, UserOut

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("auth-service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()  # raises ConfigError if secrets/config are missing
    pool = await db.create_pool(settings)
    redis = cache.create_redis_client(settings)
    try:
        await db.init_schema(pool)
        app.state.settings = settings
        app.state.pool = pool
        app.state.redis = redis
        yield
    finally:
        await pool.close()
        await redis.aclose()


# Interactive docs are disabled to reduce attack surface in production.
app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.pool


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


SettingsDep = Annotated[Settings, Depends(get_settings)]
PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]
RedisDep = Annotated[Redis, Depends(get_redis)]


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_bearer(authorization: str | None) -> str:
    if not authorization:
        raise _unauthorized()
    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise _unauthorized()
    return token.strip()


def _to_user_out(row: asyncpg.Record) -> UserOut:
    return UserOut(id=row["id"], email=row["email"], created_at=row["created_at"])


async def _dependency_unavailable(_request: Request, exc: Exception) -> JSONResponse:
    # Fail closed: never leak backend details to clients.
    logger.error("dependency failure: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Service temporarily unavailable"})


app.add_exception_handler(RedisError, _dependency_unavailable)
app.add_exception_handler(asyncpg.PostgresError, _dependency_unavailable)
app.add_exception_handler(asyncpg.InterfaceError, _dependency_unavailable)


@app.get("/healthz", response_model=HealthResponse)
async def healthz() -> HealthResponse:
    """Liveness: process is up. Does not touch dependencies."""
    return HealthResponse(status="ok")


@app.get("/readyz", response_model=HealthResponse)
async def readyz(pool: PoolDep, redis: RedisDep) -> HealthResponse:
    """Readiness: PostgreSQL and Redis are reachable."""
    await pool.fetchval("SELECT 1")
    await redis.ping()
    return HealthResponse(status="ready")


@app.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, pool: PoolDep) -> UserOut:
    email = body.email.lower()
    password_hash = await run_in_threadpool(security.hash_password, body.password)
    try:
        row = await db.insert_user(pool, email, password_hash)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    return _to_user_out(row)


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, settings: SettingsDep, pool: PoolDep, redis: RedisDep) -> TokenResponse:
    email = body.email.lower()
    row = await db.get_user_by_email(pool, email)

    if row is None:
        # Spend comparable time to a real verification to avoid user enumeration by timing.
        await run_in_threadpool(security.verify_password, security.DUMMY_HASH, body.password)
        raise _invalid_credentials()

    if not await run_in_threadpool(security.verify_password, row["password_hash"], body.password):
        raise _invalid_credentials()

    if security.needs_rehash(row["password_hash"]):
        new_hash = await run_in_threadpool(security.hash_password, body.password)
        await db.update_password_hash(pool, row["id"], new_hash)

    token, jti = security.issue_access_token(row["id"], settings)
    await cache.create_session(redis, jti, str(row["id"]), settings.access_token_ttl_seconds)
    return TokenResponse(access_token=token, expires_in=settings.access_token_ttl_seconds)


@app.get("/me", response_model=UserOut)
async def me(
    settings: SettingsDep,
    pool: PoolDep,
    redis: RedisDep,
    authorization: Annotated[str | None, Header()] = None,
) -> UserOut:
    token = _extract_bearer(authorization)
    try:
        claims = security.decode_access_token(token, settings)
    except jwt.PyJWTError:
        raise _unauthorized()

    # Signature is valid, but the session must still exist (revocation / TTL check).
    subject = await cache.get_session_subject(redis, claims["jti"])
    if subject is None or subject != claims["sub"]:
        raise _unauthorized()

    row = await db.get_user_by_id(pool, int(claims["sub"]))
    if row is None:
        raise _unauthorized()
    return _to_user_out(row)
