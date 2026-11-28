from typing import AsyncGenerator, Optional
from fastapi import Depends, HTTPException, status, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
import redis.asyncio as redis
from app.config import get_settings
from app.database import get_db_connection
from app.auth import decode_token, verify_token_type, hash_refresh_token
from app.models import User
import asyncpg


security = HTTPBearer(auto_error=False)


async def get_redis_client() -> AsyncGenerator[redis.Redis, None]:
    settings = get_settings()
    client = redis.Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password,
        db=settings.redis_db,
        decode_responses=True,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    try:
        yield client
    finally:
        await client.close()


async def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    db: asyncpg.Connection = Depends(get_db_connection),
    redis_client: redis.Redis = Depends(get_redis_client),
) -> User:
    if not credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        payload = decode_token(credentials.credentials)
        verify_token_type(payload, "access")
        user_id = payload.get("sub")
        if not user_id:
            raise ValueError("Invalid token payload")
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Check Redis cache first
    cache_key = f"user:{user_id}"
    cached_user = await redis_client.get(cache_key)
    if cached_user:
        import json
        user_data = json.loads(cached_user)
        return User(**user_data)

    # Fetch from database
    row = await db.fetchrow(
        "SELECT id, email, password_hash, full_name, is_active, created_at, updated_at "
        "FROM users WHERE id = $1 AND is_active = true",
        user_id,
    )
    if not row:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or inactive",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = User(**dict(row))

    # Cache user for 5 minutes
    import json
    await redis_client.setex(cache_key, 300, json.dumps({
        "id": str(user.id),
        "email": user.email,
        "password_hash": user.password_hash,
        "full_name": user.full_name,
        "is_active": user.is_active,
        "created_at": user.created_at.isoformat(),
        "updated_at": user.updated_at.isoformat(),
    }))

    return user


async def get_current_active_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_active:
        raise HTTPException(status_code=400, detail="Inactive user")
    return current_user
