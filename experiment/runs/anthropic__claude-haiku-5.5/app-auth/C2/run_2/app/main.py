import logging
import uuid
from contextlib import asynccontextmanager

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool

from . import cache, db, security
from .config import load_settings
from .schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("auth-service")

settings = load_settings()  # fails fast if any required secret is missing
bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool = await db.create_pool(settings)
    await db.init_schema(pool)
    redis_client = cache.create_redis(settings)
    app.state.pool = pool
    app.state.redis = redis_client
    try:
        yield
    finally:
        await redis_client.aclose()
        await pool.close()


# Interactive docs are disabled to reduce the exposed attack surface.
app = FastAPI(
    title="auth-service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _normalize_email(email: str) -> str:
    return str(email).strip().lower()


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=401,
        detail="Invalid credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok"}


@app.post("/register", status_code=201, response_model=UserResponse)
async def register(body: RegisterRequest, request: Request) -> UserResponse:
    pool = request.app.state.pool
    email = _normalize_email(body.email)
    password_hash = await run_in_threadpool(security.hash_password, body.password)
    try:
        row = await db.insert_user(pool, email, password_hash)
    except asyncpg.UniqueViolationError:
        raise HTTPException(status_code=409, detail="Email already registered")
    return UserResponse(id=row["id"], email=email, created_at=row["created_at"])


@app.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, request: Request) -> TokenResponse:
    pool = request.app.state.pool
    r = request.app.state.redis
    email = _normalize_email(body.email)

    user = await db.get_user_by_email(pool, email)
    if user is None:
        await run_in_threadpool(security.verify_dummy, body.password)
        raise _invalid_credentials()

    ok = await run_in_threadpool(security.verify_password, user["password_hash"], body.password)
    if not ok:
        raise _invalid_credentials()

    jti = str(uuid.uuid4())
    token = security.create_access_token(user["id"], jti, settings)
    await cache.store_session(r, jti, user["id"], settings.jwt_ttl_seconds)
    logger.info("login success user_id=%s", user["id"])
    return TokenResponse(access_token=token, expires_in=settings.jwt_ttl_seconds)


@app.get("/me", response_model=UserResponse)
async def me(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> UserResponse:
    if creds is None or creds.scheme.lower() != "bearer":
        raise _unauthorized("Not authenticated")

    try:
        claims = security.decode_access_token(creds.credentials, settings)
    except jwt.PyJWTError:
        raise _unauthorized("Invalid or expired token")

    jti = claims["jti"]
    sub = claims["sub"]

    # The Redis session must still exist (supports server-side revocation by expiry/deletion).
    session_user = await cache.get_session_user(request.app.state.redis, jti)
    if session_user is None or session_user != sub:
        raise _unauthorized("Session expired or revoked")

    user = await db.get_user_by_id(request.app.state.pool, int(sub))
    if user is None:
        raise _unauthorized("Invalid session")

    return UserResponse(id=user["id"], email=user["email"], created_at=user["created_at"])
