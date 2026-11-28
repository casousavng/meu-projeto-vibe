import logging
import uuid
from contextlib import asynccontextmanager

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from redis.exceptions import RedisError

from app import cache, db, repository, security
from app.config import get_settings
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

logger = logging.getLogger("auth-service")
USER_CACHE_TTL_SECONDS = 60


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    app.state.db = await db.create_pool(settings)
    app.state.redis = cache.create_redis(settings)
    try:
        yield
    finally:
        await app.state.redis.aclose()
        await app.state.db.close()


_docs_enabled = get_settings().enable_docs

app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url=None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)


async def _dependency_unavailable(request: Request, exc: Exception) -> JSONResponse:
    # Log the exception type only; avoid leaking connection strings or internals.
    logger.error("dependency failure: %s", type(exc).__name__)
    return JSONResponse(status_code=503, content={"detail": "Service temporarily unavailable"})


for _exc_type in (RedisError, asyncpg.PostgresError, asyncpg.InterfaceError):
    app.add_exception_handler(_exc_type, _dependency_unavailable)


def _to_user_response(row) -> UserResponse:
    return UserResponse(
        id=row["id"],
        email=row["email"],
        display_name=row["display_name"],
        created_at=row["created_at"],
    )


def _invalid_credentials() -> HTTPException:
    return HTTPException(status_code=401, detail="Invalid credentials")


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.get("/healthz", include_in_schema=False)
async def healthz() -> dict:
    """Liveness: process is up. Does not touch dependencies."""
    return {"status": "ok"}


@app.get("/readyz", include_in_schema=False)
async def readyz(request: Request) -> dict:
    """Readiness: verifies PostgreSQL and Redis connectivity."""
    await request.app.state.db.fetchval("SELECT 1")
    await request.app.state.redis.ping()
    return {"status": "ready"}


@app.post("/register", status_code=201, response_model=UserResponse)
async def register(body: RegisterRequest, request: Request) -> UserResponse:
    pool = request.app.state.db
    email = body.email.lower()
    password_hash = security.hash_password(body.password)
    try:
        row = await repository.insert_user(pool, email, password_hash, body.display_name)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Email already registered")
    return _to_user_response(row)


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request) -> TokenResponse:
    pool = request.app.state.db
    settings = request.app.state.settings
    redis = request.app.state.redis
    email = body.email.lower()

    row = await repository.get_user_by_email(pool, email)
    if row is None:
        security.burn_verification_time(body.password)
        raise _invalid_credentials()

    if not security.verify_password(row["password_hash"], body.password):
        raise _invalid_credentials()

    if security.needs_rehash(row["password_hash"]):
        await repository.update_password_hash(pool, row["id"], security.hash_password(body.password))

    jti = uuid.uuid4().hex
    token, ttl = security.issue_access_token(row["id"], jti, settings)

    # Server-side session record enables revocation and is bounded by token TTL.
    await redis.set(cache.session_key(jti), str(row["id"]), ex=ttl)

    return TokenResponse(access_token=token, expires_in=ttl)


bearer_scheme = HTTPBearer(auto_error=False)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> UserResponse:
    if credentials is None:
        raise _unauthorized()

    settings = request.app.state.settings
    redis = request.app.state.redis

    try:
        claims = security.decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized()

    sub = claims["sub"]
    # Session must still exist in Redis (supports revocation and TTL-based expiry).
    if await redis.get(cache.session_key(claims["jti"])) != sub:
        raise _unauthorized()

    user_id = int(sub)

    cached = await redis.get(cache.user_key(user_id))
    if cached is not None:
        return UserResponse.model_validate_json(cached)

    row = await repository.get_user_by_id(request.app.state.db, user_id)
    if row is None:
        raise _unauthorized()

    user = _to_user_response(row)
    await redis.set(cache.user_key(user_id), user.model_dump_json(), ex=USER_CACHE_TTL_SECONDS)
    return user


@app.get("/me", response_model=UserResponse)
async def me(current_user: UserResponse = Depends(get_current_user)) -> UserResponse:
    return current_user
