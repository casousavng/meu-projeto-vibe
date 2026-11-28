import asyncio
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID, uuid4

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings, get_settings
from app.db import Database
from app.models import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from app.redis_client import RedisStore
from app.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_dummy_password,
    verify_password,
)

db = Database()
redis_store = RedisStore()
bearer_scheme = HTTPBearer(auto_error=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    await db.connect(settings)
    await redis_store.connect(settings)
    try:
        yield
    finally:
        await redis_store.close()
        await db.close()


settings_for_init = get_settings()
app = FastAPI(
    title="Authentication Microservice",
    version="1.0.0",
    docs_url=None if settings_for_init.app_env == "production" else "/docs",
    redoc_url=None if settings_for_init.app_env == "production" else "/redoc",
    openapi_url=None if settings_for_init.app_env == "production" else "/openapi.json",
    lifespan=lifespan,
)


@app.get("/healthz", include_in_schema=False)
async def healthz() -> JSONResponse:
    try:
        await db.ping()
        await redis_store.ping()
        return JSONResponse(status_code=status.HTTP_200_OK, content={"status": "ok"})
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unhealthy"},
        )


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(payload: RegisterRequest) -> UserResponse:
    normalized_email = payload.email.lower().strip()
    user_id = uuid4()
    password_hash = await asyncio.to_thread(hash_password, payload.password)

    try:
        record = await db.create_user(
            user_id=user_id,
            email=normalized_email,
            password_hash=password_hash,
            full_name=payload.full_name.strip(),
        )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        ) from exc

    return UserResponse.model_validate(dict(record))


@app.post("/login", response_model=TokenResponse, status_code=status.HTTP_200_OK)
async def login(
    payload: LoginRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenResponse:
    normalized_email = payload.email.lower().strip()
    user_record = await db.get_user_by_email(normalized_email)

    if user_record is None:
        await asyncio.to_thread(verify_dummy_password, payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    is_valid = await asyncio.to_thread(
        verify_password,
        payload.password,
        user_record["password_hash"],
    )
    if not is_valid:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user_record["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )

    access_token, jti, ttl_seconds = create_access_token(user_record["id"], settings)
    await redis_store.store_session(jti=jti, user_id=user_record["id"], ttl_seconds=ttl_seconds)

    user_response = UserResponse(
        id=user_record["id"],
        email=user_record["email"],
        full_name=user_record["full_name"],
        is_active=user_record["is_active"],
        created_at=user_record["created_at"],
    )
    await redis_store.cache_user(
        user_id=user_record["id"],
        user_json=user_response.model_dump_json(),
        ttl_seconds=min(settings.user_cache_ttl_seconds, ttl_seconds),
    )

    return TokenResponse(
        access_token=access_token,
        token_type="bearer",
        expires_in=ttl_seconds,
    )


@app.get("/me", response_model=UserResponse, status_code=status.HTTP_200_OK)
async def get_me(
    credentials: Annotated[HTTPAuthorizationCredentials, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UserResponse:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        claims = decode_access_token(credentials.credentials, settings)
        user_id = UUID(claims["sub"])
        jti = str(claims["jti"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise unauthorized from exc

    if not await redis_store.session_exists(jti):
        raise unauthorized

    cached_user = await redis_store.get_cached_user(user_id)
    if cached_user is not None:
        user_response = UserResponse.model_validate_json(cached_user)
        if not user_response.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is inactive",
            )
        return user_response

    user_record = await db.get_user_by_id(user_id)
    if user_record is None:
        raise unauthorized

    user_response = UserResponse.model_validate(dict(user_record))
    if not user_response.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is inactive",
        )

    await redis_store.cache_user(
        user_id=user_id,
        user_json=user_response.model_dump_json(),
        ttl_seconds=settings.user_cache_ttl_seconds,
    )
    return user_response
