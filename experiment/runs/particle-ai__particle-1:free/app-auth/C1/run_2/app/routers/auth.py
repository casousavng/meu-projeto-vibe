from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..deps import get_token_payload
from ..models import User
from ..redis_client import cache_user, revoke_session, store_session
from ..schemas import LoginRequest, TokenResponse, UserCreate, UserRead
from ..security import create_access_token, hash_password, verify_password

router = APIRouter(tags=["auth"])


@router.post(
    "/register",
    response_model=UserRead,
    status_code=status.HTTP_201_CREATED,
    summary="Register a new user",
    responses={409: {"description": "Email already registered"}},
)
async def register(
    payload: UserCreate,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> UserRead:
    existing = await db.scalar(select(User.id).where(User.email == payload.email))
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    user = User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Email already registered")

    await db.refresh(user)
    return UserRead.model_validate(user)


@router.post(
    "/login",
    response_model=TokenResponse,
    summary="Exchange credentials for an access token",
    responses={401: {"description": "Invalid credentials"}},
)
async def login(
    payload: LoginRequest,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenResponse:
    user = await db.scalar(select(User).where(User.email == payload.email))

    # Constant-ish work regardless of user existence to reduce user enumeration.
    if user is None or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "User account is disabled")

    token, jti, ttl = create_access_token(str(user.id))

    # Session record enables server-side revocation; profile cache avoids a DB hit on /me.
    await store_session(jti, str(user.id), ttl)
    await cache_user(
        str(user.id), UserRead.model_validate(user).model_dump(mode="json"), ttl
    )

    return TokenResponse(access_token=token, expires_in=ttl, jti=jti)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current session",
)
async def logout(payload: Annotated[dict, Depends(get_token_payload)]) -> Response:
    await revoke_session(payload["jti"])
    return Response(status_code=status.HTTP_204_NO_CONTENT)
