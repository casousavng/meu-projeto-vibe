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
    init_db,
)
from app.redis_client import (
    cache_user_profile,
    create_redis_client,
    get_cached_user_profile,
    get_session_user_id,
    store_session,
)
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserResponse
from app.security import (
    create_access_token,
    decode_access_token,
    hash_password,
    verify_dummy_password,
    verify_password,
)

bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db_pool = await create_db_pool(settings)
    await init_db(db_pool)
    redis_client = create_redis_client(settings)

    app.state.settings = settings
    app.state.db_pool = db_pool
    app.state.redis_client = redis_client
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
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_db_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


def get_redis(request: Request):
    return request.app.state.redis_client


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz(
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client=Depends(get_redis),
) -> dict[str, str]:
    try:
        async with db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1;")
        await redis_client.ping()
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Dependency health check failed.",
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
    hashed_pw = hash_password(payload.password)
    try:
        user_record = await create_user(
            pool=db_pool,
            user_id=uuid4(),
            email=payload.email,
            hashed_password=hashed_pw,
            full_name=payload.full_name,
        )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        ) from exc

    return UserResponse(**user_record)


@app.post(
    "/login",
    response_model=TokenResponse,
    status_code=status.HTTP_200_OK,
)
async def login(
    payload: LoginRequest,
    settings: Annotated[Settings, Depends(get_app_settings)],
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client=Depends(get_redis),
) -> TokenResponse:
    user_record = await get_user_by_email(db_pool, payload.email)
    if user_record is None:
        verify_dummy_password(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not verify_password(payload.password, user_record["hashed_password"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user_record["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive.",
        )

    user_id = str(user_record["id"])
    token, jti, expires_in = create_access_token(user_id=user_id, settings=settings)

    await store_session(
        client=redis_client,
        jti=jti,
        user_id=user_id,
        ttl_seconds=expires_in,
    )
    user_profile = UserResponse(**user_record)
    await cache_user_profile(
        client=redis_client,
        user_id=user_id,
        profile_json=user_profile.model_dump_json(),
    )

    return TokenResponse(
        access_token=token,
        expires_in=expires_in,
    )


@app.get(
    "/me",
    response_model=UserResponse,
    status_code=status.HTTP_200_OK,
)
async def get_me(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    db_pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    redis_client=Depends(get_redis),
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_access_token(credentials.credentials, settings)
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_id = str(claims["sub"])
    jti = str(claims["jti"])

    session_user_id = await get_session_user_id(redis_client, jti)
    if session_user_id is None or session_user_id != user_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    cached_profile = await get_cached_user_profile(redis_client, user_id)
    if cached_profile is not None:
        user_profile = UserResponse.model_validate_json(cached_profile)
        if not user_profile.is_active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User account is inactive.",
            )
        return user_profile

    try:
        user_uuid = UUID(user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid token subject.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    user_record = await get_user_by_id(db_pool, user_uuid)
    if user_record is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_profile = UserResponse(**user_record)
    if not user_profile.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is inactive.",
        )

    await cache_user_profile(
        client=redis_client,
        user_id=user_id,
        profile_json=user_profile.model_dump_json(),
    )
    return user_profile
