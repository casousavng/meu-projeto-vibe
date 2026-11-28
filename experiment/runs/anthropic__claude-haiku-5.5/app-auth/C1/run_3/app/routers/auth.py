import asyncio
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache import SessionCache
from app.config import get_settings
from app.database import get_db
from app.dependencies import get_cache, get_current_user
from app.models import User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import create_access_token, hash_password, verify_password

router = APIRouter(tags=["auth"])

# Used to equalize timing when the email does not exist (prevents user enumeration).
_DUMMY_HASH = hash_password("timing-equalization-dummy")


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(payload: RegisterRequest, db: AsyncSession = Depends(get_db)) -> UserOut:
    email = payload.email.lower()
    password_hash = await asyncio.to_thread(hash_password, payload.password)

    user = User(email=email, full_name=payload.full_name, password_hash=password_hash)
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenResponse)
async def login(
    payload: LoginRequest,
    db: AsyncSession = Depends(get_db),
    cache: SessionCache = Depends(get_cache),
) -> TokenResponse:
    settings = get_settings()
    email = payload.email.lower()

    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    hashed = user.password_hash if user else _DUMMY_HASH
    password_ok = await asyncio.to_thread(verify_password, payload.password, hashed)

    if user is None or not password_ok or not user.is_active:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    session_id = str(uuid4())
    await cache.create_session(session_id, user.id, ttl=settings.access_token_ttl_seconds)
    await cache.set_user(UserOut.model_validate(user))

    token = create_access_token(user.id, session_id, settings)
    return TokenResponse(access_token=token, expires_in=settings.access_token_ttl_seconds)


@router.get("/me", response_model=UserOut)
async def me(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    return current_user
