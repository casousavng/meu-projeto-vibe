from contextlib import asynccontextmanager
from datetime import datetime
from uuid import UUID
import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from app.config import Settings, get_settings
from app.db import Database
from app.redis_client import RedisSessionStore
from app.security import (
    create_access_token,
    decode_access_token,
    dummy_verify,
    hash_password,
    verify_password,
)

bearer_scheme = HTTPBearer(auto_error=False)


class RegisterRequest(BaseModel):
    email: EmailStr
    username: str = Field(..., min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(..., min_length=12, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=1, max_length=128)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: EmailStr
    username: str
    is_active: bool
    created_at: datetime


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    db = Database(
        dsn=settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )
    redis_store = RedisSessionStore(redis_url=settings.redis_url)

    await db.connect()
    await redis_store.connect()

    app.state.settings = settings
    app.state.db = db
    app.state.redis = redis_store
    try:
        yield
    finally:
        await redis_store.disconnect()
        await db.disconnect()


app = FastAPI(
    title="Auth Microservice",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
)


def get_db(request: Request) -> Database:
    return request.app.state.db


def get_redis(request: Request) -> RedisSessionStore:
    return request.app.state.redis


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


@app.get("/healthz", status_code=status.HTTP_200_OK)
async def healthz(
    db: Database = Depends(get_db),
    redis_store: RedisSessionStore = Depends(get_redis),
) -> dict[str, str]:
    db_ok = await db.healthcheck()
    redis_ok = await redis_store.healthcheck()
    if not (db_ok and redis_ok):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Service dependencies unavailable",
        )
    return {"status": "ok"}


@app.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
async def register(
    payload: RegisterRequest,
    db: Database = Depends(get_db),
) -> UserResponse:
    normalized_email = payload.email.strip().lower()
    normalized_username = payload.username.strip()
    password_hash = hash_password(payload.password)

    try:
        user = await db.create_user(
            email=normalized_email,
            username=normalized_username,
            password_hash=password_hash,
        )
    except asyncpg.UniqueViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with the provided email or username already exists",
        ) from exc

    return UserResponse(**dict(user))


@app.post("/login", response_model=TokenResponse, status_code=status.HTTP_200_OK)
async def login(
    payload: LoginRequest,
    db: Database = Depends(get_db),
    redis_store: RedisSessionStore = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    normalized_email = payload.email.strip().lower()
    user = await db.get_user_by_email(normalized_email)

    if user is None:
        dummy_verify(payload.password)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if not verify_password(payload.password, user["password_hash"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    if not user["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is disabled",
        )

    token, jti, ttl_seconds = create_access_token(
        subject=str(user["id"]),
        secret_key=settings.jwt_secret_key,
        algorithm=settings.jwt_algorithm,
        expires_minutes=settings.access_token_expire_minutes,
    )
    await redis_store.store_session(
        jti=jti,
        user_id=str(user["id"]),
        ttl_seconds=ttl_seconds,
    )

    return TokenResponse(access_token=token, expires_in=ttl_seconds)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Database = Depends(get_db),
    redis_store: RedisSessionStore = Depends(get_redis),
    settings: Settings = Depends(get_app_settings),
) -> UserResponse:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        token_data = decode_access_token(
            token=credentials.credentials,
            secret_key=settings.jwt_secret_key,
            algorithm=settings.jwt_algorithm,
        )
        user_id = UUID(str(token_data["sub"]))
        jti = str(token_data["jti"])
    except (ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    cached_user_id = await redis_store.get_session_user_id(jti)
    if cached_user_id is None or cached_user_id != str(user_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = await db.get_user_by_id(user_id)
    if user is None or not user["is_active"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return UserResponse(**dict(user))


@app.get("/me", response_model=UserResponse, status_code=status.HTTP_200_OK)
async def get_me(current_user: UserResponse = Depends(get_current_user)) -> UserResponse:
    return current_user
