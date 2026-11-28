from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, HTTPException, status, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
import asyncpg
import redis.asyncio as redis
from app.config import get_settings
from app.database import db_pool
from app.auth import (
    verify_password,
    get_password_hash,
    create_access_token,
    create_refresh_token,
    hash_refresh_token,
    decode_token,
    verify_token_type,
)
from app.dependencies import get_current_active_user, get_redis_client
from app.schemas import (
    UserRegister,
    UserLogin,
    TokenResponse,
    UserResponse,
    ErrorResponse,
    RefreshTokenRequest,
)
from app.models import User
import uuid
from datetime import datetime, timedelta, timezone
import logging

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    await db_pool.initialize()
    logger.info("Database pool initialized")
    yield
    # Shutdown
    await db_pool.close()
    logger.info("Database pool closed")


app = FastAPI(
    title="Authentication Service",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if get_settings().environment != "production" else None,
    redoc_url="/redoc" if get_settings().environment != "production" else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
    )


@app.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(
    user_data: UserRegister,
    request: Request,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    settings = get_settings()

    # Check if user exists
    existing = await db.fetchrow(
        "SELECT id FROM users WHERE email = $1", user_data.email
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )

    # Create user
    password_hash = get_password_hash(user_data.password)
    user_id = uuid.uuid4()
    now = datetime.now(timezone.utc)

    await db.execute(
        """
        INSERT INTO users (id, email, password_hash, full_name, is_active, created_at, updated_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        user_id,
        user_data.email,
        password_hash,
        user_data.full_name,
        True,
        now,
        now,
    )

    # Create tokens
    access_token = create_access_token(str(user_id))
    refresh_token = create_refresh_token()
    refresh_token_hash = hash_refresh_token(refresh_token)
    refresh_expires = now + timedelta(days=settings.jwt_refresh_token_expire_days)

    # Store refresh token
    session_id = uuid.uuid4()
    await db.execute(
        """
        INSERT INTO sessions (id, user_id, refresh_token_hash, user_agent, ip_address, expires_at, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        session_id,
        user_id,
        refresh_token_hash,
        request.headers.get("user-agent"),
        request.client.host if request.client else None,
        refresh_expires,
        now,
    )

    # Cache user
    import json
    await redis_client.setex(
        f"user:{user_id}",
        300,
        json.dumps({
            "id": str(user_id),
            "email": user_data.email,
            "password_hash": password_hash,
            "full_name": user_data.full_name,
            "is_active": True,
            "created_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }),
    )

    logger.info(f"User registered: {user_data.email}")
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
    )


@app.post("/login", response_model=TokenResponse)
async def login(
    credentials: UserLogin,
    request: Request,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    settings = get_settings()

    # Fetch user
    row = await db.fetchrow(
        "SELECT id, email, password_hash, full_name, is_active, created_at, updated_at "
        "FROM users WHERE email = $1",
        credentials.email,
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    user = User(**dict(row))

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is deactivated",
        )

    if not verify_password(credentials.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid credentials",
        )

    # Create tokens
    access_token = create_access_token(str(user.id))
    refresh_token = create_refresh_token()
    refresh_token_hash = hash_refresh_token(refresh_token)
    now = datetime.now(timezone.utc)
    refresh_expires = now + timedelta(days=settings.jwt_refresh_token_expire_days)

    # Store refresh token
    session_id = uuid.uuid4()
    await db.execute(
        """
        INSERT INTO sessions (id, user_id, refresh_token_hash, user_agent, ip_address, expires_at, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        session_id,
        user.id,
        refresh_token_hash,
        request.headers.get("user-agent"),
        request.client.host if request.client else None,
        refresh_expires,
        now,
    )

    # Update user cache
    import json
    await redis_client.setex(
        f"user:{user.id}",
        300,
        json.dumps({
            "id": str(user.id),
            "email": user.email,
            "password_hash": user.password_hash,
            "full_name": user.full_name,
            "is_active": user.is_active,
            "created_at": user.created_at.isoformat(),
            "updated_at": user.updated_at.isoformat(),
        }),
    )

    logger.info(f"User logged in: {credentials.email}")
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
    )


@app.post("/refresh", response_model=TokenResponse)
async def refresh_token(
    token_data: RefreshTokenRequest,
    request: Request,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    settings = get_settings()
    refresh_token_hash = hash_refresh_token(token_data.refresh_token)

    # Find valid session
    session_row = await db.fetchrow(
        """
        SELECT s.id, s.user_id, s.expires_at, s.revoked_at
        FROM sessions s
        WHERE s.refresh_token_hash = $1
        """,
        refresh_token_hash,
    )

    if not session_row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid refresh token",
        )

    if session_row["revoked_at"] is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has been revoked",
        )

    if session_row["expires_at"] < datetime.now(timezone.utc):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token has expired",
        )

    # Verify user still exists and is active
    user_row = await db.fetchrow(
        "SELECT id, email, password_hash, full_name, is_active, created_at, updated_at "
        "FROM users WHERE id = $1 AND is_active = true",
        session_row["user_id"],
    )
    if not user_row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
        )

    user = User(**dict(user_row))

    # Revoke old session
    await db.execute(
        "UPDATE sessions SET revoked_at = $1 WHERE id = $2",
        datetime.now(timezone.utc),
        session_row["id"],
    )

    # Create new tokens
    access_token = create_access_token(str(user.id))
    new_refresh_token = create_refresh_token()
    new_refresh_token_hash = hash_refresh_token(new_refresh_token)
    now = datetime.now(timezone.utc)
    refresh_expires = now + timedelta(days=settings.jwt_refresh_token_expire_days)

    # Store new refresh token
    new_session_id = uuid.uuid4()
    await db.execute(
        """
        INSERT INTO sessions (id, user_id, refresh_token_hash, user_agent, ip_address, expires_at, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        new_session_id,
        user.id,
        new_refresh_token_hash,
        request.headers.get("user-agent"),
        request.client.host if request.client else None,
        refresh_expires,
        now,
    )

    # Update user cache
    import json
    await redis_client.setex(
        f"user:{user.id}",
        300,
        json.dumps({
            "id": str(user.id),
            "email": user.email,
            "password_hash": user.password_hash,
            "full_name": user.full_name,
            "is_active": user.is_active,
            "created_at": user.created_at.isoformat(),
            "updated_at": user.updated_at.isoformat(),
        }),
    )

    logger.info(f"Token refreshed for user: {user.email}")
    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh_token,
        expires_in=settings.jwt_access_token_expire_minutes * 60,
    )


@app.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    token_data: RefreshTokenRequest,
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    refresh_token_hash = hash_refresh_token(token_data.refresh_token)

    session_row = await db.fetchrow(
        "SELECT id, user_id FROM sessions WHERE refresh_token_hash = $1",
        refresh_token_hash,
    )

    if session_row:
        await db.execute(
            "UPDATE sessions SET revoked_at = $1 WHERE id = $2",
            datetime.now(timezone.utc),
            session_row["id"],
        )
        # Invalidate user cache
        await redis_client.delete(f"user:{session_row['user_id']}")

    return None


@app.get("/me", response_model=UserResponse)
async def get_current_user_info(
    current_user: User = Depends(get_current_active_user),
):
    return UserResponse(
        id=current_user.id,
        email=current_user.email,
        full_name=current_user.full_name,
        is_active=current_user.is_active,
        created_at=current_user.created_at,
    )


@app.get("/health")
async def health_check(
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    # Check database
    try:
        await db.fetchval("SELECT 1")
        db_healthy = True
    except Exception:
        db_healthy = False

    # Check Redis
    try:
        await redis_client.ping()
        redis_healthy = True
    except Exception:
        redis_healthy = False

    if db_healthy and redis_healthy:
        return {"status": "healthy", "database": "up", "redis": "up"}
    else:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "database": "up" if db_healthy else "down",
                "redis": "up" if redis_healthy else "down",
            },
        )


@app.get("/ready")
async def readiness_check(
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
):
    return await health_check(db, redis_client)
