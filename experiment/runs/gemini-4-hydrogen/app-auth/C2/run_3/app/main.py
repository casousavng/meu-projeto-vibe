import uuid
from contextlib import asynccontextmanager

import asyncpg
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.cache import (
    check_redis_health,
    create_redis_client,
    get_session_user_id,
    store_session,
)
from app.config import Settings, get_settings
from app.db import (
    check_db_health,
    create_db_pool,
    create_user,
    get_user_by_email,
    get_user_by_id,
)
from app.models import (
    LoginRequest,
    RegisterRequest,
    TokenResponse,
    UserResponse,
)
from app.security import (
    create_access_token,
    decode_access_token,
    dummy_verify,
    hash_password,
    verify_password,
)

bearer_scheme = HTTPBearer(auto_error=False)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings
    app.state.db_pool = await create_db_pool(settings)
    app.state.redis = await create_redis_client(settings)
    try:
        yield
    finally:
        await app.state.redis.aclose()
        await app.state.db_pool.close()


app = FastAPI(
    title="Authentication Microservice",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


@app.get("/health", status_code=status.HTTP_200_OK)
async def health_check(request: Request):
    try:
        db_ok = await check_db_health(request.app.state.db_pool)
        redis_ok = await check_redis_health(request.app.state.redis)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service dependency unhealthy",
        ) from exc

    if not (db_ok and redis_ok):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service dependency unhealthy",
        )
    return {"status": "healthy"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(payload: RegisterRequest, request: Request):
    pool = request.app.state.db_pool
    normalized_email = payload.email.lower()

    existing = await get_user_by_email(pool, normalized_email)
    if existing is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    user_id = uuid.uuid4()
    password_hash = hash_password(payload.password)

    try:
        record = await create_user(pool, user_id, normalized_email, password_hash)
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        ) from exc

    return UserResponse(
        id=record["id"],
        email=record["email"],
        created_at=record["created_at"],
    )


@app.post("/login", response_model=TokenResponse, status_code=status.HTTP_200_OK)
async def login(
    payload: LoginRequest,
    request: Request,
    settings: Settings = Depends(get_app_settings),
):
    pool = request.app.state.db_pool
    redis_client = request.app.state.redis
    normalized_email = payload.email.lower()

    user = await get_user_by_email(pool, normalized_email)
    if user is None:
        dummy_verify(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, jti, ttl_seconds = create_access_token(user["id"], settings)
    await store_session(redis_client, jti, str(user["id"]), ttl_seconds)

    return TokenResponse(
        access_token=token,
        expires_in=ttl_seconds,
    )


@app.get("/me", response_model=UserResponse, status_code=status.HTTP_200_OK)
async def get_me(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    settings: Settings = Depends(get_app_settings),
):
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_access_token(credentials.credentials, settings)
        user_id = uuid.UUID(claims["sub"])
        jti = str(claims["jti"])
    except (jwt.PyJWTError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    cached_user_id = await get_session_user_id(request.app.state.redis, jti)
    if cached_user_id is None or cached_user_id != str(user_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await get_user_by_id(request.app.state.db_pool, user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return UserResponse(
        id=user["id"],
        email=user["email"],
        created_at=user["created_at"],
    )
