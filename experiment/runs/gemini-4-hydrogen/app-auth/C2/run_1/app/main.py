from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID, uuid4

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.db import (
    create_db_pool,
    create_user,
    get_user_by_email,
    get_user_by_id,
    init_schema,
)
from app.redis_client import (
    cache_user_profile,
    create_redis_client,
    get_cached_user_profile,
    store_session,
    verify_session,
)
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from app.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db_pool = await create_db_pool(settings)
    await init_schema(db_pool)
    redis_client = create_redis_client(settings)
    await redis_client.ping()

    app.state.settings = settings
    app.state.db_pool = db_pool
    app.state.redis = redis_client

    try:
        yield
    finally:
        await redis_client.aclose()
        await db_pool.close()


app = FastAPI(
    title="Auth Microservice",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


def get_redis(request: Request):
    return request.app.state.redis


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz(
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[object, Depends(get_redis)],
) -> dict[str, str]:
    try:
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1;")
        await redis_client.ping()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dependency health check failed",
        ) from exc
    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
) -> UserResponse:
    password_hash = await hash_password(payload.password)
    user_id = uuid4()

    try:
        user = await create_user(
            pool=db_pool,
            user_id=user_id,
            email=payload.email,
            full_name=payload.full_name,
            password_hash=password_hash,
        )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email is already registered",
        ) from exc

    return UserResponse(**user)


@app.post("/login", response_model=TokenResponse, status_code=status.HTTP_200_OK)
async def login(
    payload: LoginRequest,
    settings: Annotated[Settings, Depends(get_app_settings)],
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[object, Depends(get_redis)],
) -> TokenResponse:
    user = await get_user_by_email(db_pool, payload.email)
    stored_hash = user["password_hash"] if user is not None else None

    valid = await verify_password(stored_hash, payload.password)
    if not valid or user is None or not user["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, jti, ttl_seconds = create_access_token(user["id"], settings)
    await store_session(redis_client, jti=jti, user_id=user["id"], ttl_seconds=ttl_seconds)
    await cache_user_profile(
        redis_client,
        user=user,
        ttl_seconds=settings.USER_CACHE_TTL_SECONDS,
    )

    return TokenResponse(access_token=token, expires_in=ttl_seconds)


@app.get("/me", response_model=UserResponse, status_code=status.HTTP_200_OK)
async def get_me(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client: Annotated[object, Depends(get_redis)],
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_access_token(credentials.credentials, settings)
        user_id = UUID(claims["sub"])
        jti = str(claims["jti"])
    except (jwt.PyJWTError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    session_valid = await verify_session(redis_client, jti=jti, user_id=user_id)
    if not session_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    cached_user = await get_cached_user_profile(redis_client, user_id)
    if cached_user is not None:
        if not cached_user.get("is_active", False):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is inactive",
            )
        return UserResponse(**cached_user)

    user = await get_user_by_id(db_pool, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive",
        )

    await cache_user_profile(
        redis_client,
        user=user,
        ttl_seconds=settings.USER_CACHE_TTL_SECONDS,
    )
    return UserResponse(**user)
