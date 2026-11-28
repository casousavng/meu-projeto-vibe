"""POST /register, POST /login, GET /me (plus refresh + logout)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import redis_client
from app.config import get_settings
from app.deps import RedisDep, SessionDep, bearer_scheme, get_current_user
from app.models import User
from app.schemas import (
    LoginRequest,
    RefreshRequest,
    RegisterRequest,
    TokenPair,
    UserPublic,
)
from app.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
    verify_password_dummy,
)

router = APIRouter(tags=["auth"])
settings = get_settings()

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}
_BAD_CREDENTIALS = "invalid email or password"


def _issue_token_pair(user: User) -> TokenPair:
    """Create a session, an access token and a rotating refresh token."""
    session_id = uuid.uuid4()
    access_token, access_jti, _ = create_access_token(user.id, session_id)
    refresh_token, refresh_jti, _ = create_refresh_token(user.id, session_id)
    return TokenPair(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.access_token_ttl_seconds,
    ), access_jti, refresh_jti, session_id  # type: ignore[return-value]


async def _persist_tokens(
    redis: RedisDep,
    *,
    user_id: uuid.UUID,
    session_id: uuid.UUID,
    access_jti: str,
    refresh_jti: str,
) -> None:
    await redis_client.store_refresh(
        refresh_jti,
        user_id=str(user_id),
        session_id=str(session_id),
        access_jti=access_jti,
        ttl_seconds=settings.refresh_token_ttl_seconds,
    )
    await redis_client.store_session(
        access_jti,
        user_id=str(user_id),
        session_id=str(session_id),
        refresh_jti=refresh_jti,
        ttl_seconds=settings.access_token_ttl_seconds,
    )


@router.post(
    "/register",
    response_model=UserPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new user account",
)
async def register(payload: RegisterRequest, session: SessionDep) -> UserPublic:
    email = payload.email.lower()

    if await session.scalar(select(User.id).where(User.email == email)) is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an account with this email already exists"
        )

    user = User(
        email=email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:  # lost a race against a concurrent registration
        await session.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT, "an account with this email already exists"
        ) from None

    await session.refresh(user)
    return UserPublic.model_validate(user)


@router.post("/login", response_model=TokenPair, summary="Exchange credentials for tokens")
async def login(
    payload: LoginRequest, session: SessionDep, redis: RedisDep
) -> TokenPair:
    email = payload.email.lower()
    user = await session.scalar(select(User).where(User.email == email))

    if user is None:
        verify_password_dummy(payload.password)  # constant-ish time
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, _BAD_CREDENTIALS, headers=_UNAUTHORIZED_HEADERS
        )

    if not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, _BAD_CREDENTIALS, headers=_UNAUTHORIZED_HEADERS
        )

    if not user.is_active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "account is disabled")

    token_pair, access_jti, refresh_jti, session_id = _issue_token_pair(user)
    await _persist_tokens(
        redis,
        user_id=user.id,
        session_id=session_id,
        access_jti=access_jti,
        refresh_jti=refresh_jti,
    )

    user.last_login_at = datetime.now(timezone.utc)
    await session.commit()
    return token_pair


@router.get("/me", response_model=UserPublic, summary="Return the authenticated user")
async def read_me(
    user: Annotated[User, Depends(get_current_user)],
) -> UserPublic:
    return UserPublic.model_validate(user)


@router.post("/refresh", response_model=TokenPair, summary="Rotate the token pair")
async def refresh(
    payload: RefreshRequest, session: SessionDep, redis: RedisDep
) -> TokenPair:
    try:
        claims = decode_token(payload.refresh_token, "refresh")
    except TokenError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, exc.detail, headers=_UNAUTHORIZED_HEADERS
        ) from exc

    refresh_jti = claims["jti"]

    # Single use: the key is deleted as it is read.
    record = await redis_client.consume_refresh(refresh_jti)
    if record is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "refresh token is invalid, expired or already used",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(claims["sub"])
    except (ValueError, TypeError) as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "invalid token subject", headers=_UNAUTHORIZED_HEADERS
        ) from exc

    user = await session.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "user is not allowed to refresh",
            headers=_UNAUTHORIZED_HEADERS,
        )

    # Invalidate the access token that was paired with this refresh token.
    old_access_jti = record.get("access_jti")
    if old_access_jti:
        await redis_client.delete_session(old_access_jti)

    token_pair, new_access_jti, new_refresh_jti, session_id = _issue_token_pair(user)
    await _persist_tokens(
        redis,
        user_id=user.id,
        session_id=session_id,
        access_jti=new_access_jti,
        refresh_jti=new_refresh_jti,
    )
    return token_pair


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current session (access + refresh)",
)
async def logout(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    redis: RedisDep,
) -> None:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "not authenticated", headers=_UNAUTHORIZED_HEADERS
        )

    try:
        claims = decode_token(credentials.credentials, "access")
    except TokenError as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, exc.detail, headers=_UNAUTHORIZED_HEADERS
        ) from exc

    jti = claims["jti"]
    record = await redis_client.load_session(jti)
    if record is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session expired or revoked",
            headers=_UNAUTHORIZED_HEADERS,
        )

    await redis_client.delete_session(jti)
    refresh_jti = record.get("refresh_jti")
    if refresh_jti:
        await redis_client.delete_refresh(refresh_jti)
