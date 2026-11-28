"""Authentication endpoints: /register, /login, /refresh, /logout, /me."""

from __future__ import annotations

import logging
import time
import uuid

import jwt
from fastapi import APIRouter, HTTPException, Request, Response, status

from ..database import fetch_user_by_email, fetch_user_by_id, update_password_hash
from ..deps import ClientIpDep, CurrentUserDep, PoolDep, SessionStoreDep, SettingsDep
from ..models import (
    ErrorResponse,
    LoginRequest,
    MessageResponse,
    RefreshRequest,
    RegisterRequest,
    TokenResponse,
    UserPublic,
)
from ..security import (
    WeakPasswordError,
    create_access_token,
    decode_access_token,
    generate_refresh_token,
    hash_password,
    needs_rehash,
    validate_password_strength,
    verify_password,
    verify_password_dummy,
)

logger = logging.getLogger("auth-service.routes")

router = APIRouter(tags=["authentication"])

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}
_INVALID_CREDENTIALS = "invalid e-mail or password"


# --------------------------------------------------------------------- helpers
def _set_auth_cookies(
    response: Response,
    settings: SettingsDep,
    *,
    access_token: str,
    refresh_token: str,
) -> None:
    common = {
        "secure": settings.cookie_secure,
        "httponly": True,
        "samesite": settings.cookie_samesite,
        "path": "/",
    }
    response.set_cookie(
        settings.cookie_access_name,
        access_token,
        max_age=settings.access_token_ttl_seconds,
        **common,
    )
    response.set_cookie(
        settings.cookie_refresh_name,
        refresh_token,
        max_age=settings.refresh_token_ttl_seconds,
        **common,
    )


def _clear_auth_cookies(response: Response, settings: SettingsDep) -> None:
    for name in (settings.cookie_access_name, settings.cookie_refresh_name):
        response.delete_cookie(
            name,
            path="/",
            secure=settings.cookie_secure,
            httponly=True,
            samesite=settings.cookie_samesite,
        )


# -------------------------------------------------------------------- register
@router.post(
    "/register",
    status_code=status.HTTP_201_CREATED,
    response_model=UserPublic,
    responses={
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
)
async def register(
    payload: RegisterRequest,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
    ip: ClientIpDep,
) -> UserPublic:
    if not await store.check_rate_limit("register", ip, limit=5, window_seconds=3600):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many registration attempts",
            headers={"Retry-After": "3600"},
        )

    try:
        validate_password_strength(payload.password, payload.email)
    except WeakPasswordError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)
        ) from exc

    password_hash = hash_password(payload.password)

    async with pool.acquire() as conn:
        user = await insert_user(conn, payload.email, password_hash)

    if user is None:
        # Deliberately generic: do not confirm whether an account exists.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "registration could not be completed for the supplied details",
        )

    logger.info("registered user id=%s", user.id)
    return UserPublic(id=user.id, email=user.email, created_at=user.created_at)


# ----------------------------------------------------------------------- login
@router.post(
    "/login",
    response_model=TokenResponse,
    responses={
        401: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
)
async def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
    ip: ClientIpDep,
) -> TokenResponse:
    if not await store.check_rate_limit(
        "login", f"{ip}:{payload.email}", limit=10, window_seconds=900
    ):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many login attempts",
            headers={"Retry-After": "900"},
        )

    async with pool.acquire() as conn:
        user = await fetch_user_by_email(conn, payload.email)

    if user is None or user.disabled:
        verify_password_dummy(payload.password)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            _INVALID_CREDENTIALS,
            headers=_UNAUTHORIZED_HEADERS,
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            _INVALID_CREDENTIALS,
            headers=_UNAUTHORIZED_HEADERS,
        )

    if needs_rehash(user.password_hash):
        async with pool.acquire() as conn:
            await update_password_hash(conn, user.id, hash_password(payload.password))

    session = await store.create_session(
        user_id=user.id,
        user_agent=request.headers.get("user-agent", ""),
        ip=ip,
    )

    access_token, expires_in = create_access_token(
        settings, user_id=user.id, session_id=session.sid, jti=session.jti
    )
    refresh_token = generate_refresh_token()
    await store.store_refresh_token(refresh_token, session.sid)

    _set_auth_cookies(
        response, settings, access_token=access_token, refresh_token=refresh_token
    )

    logger.info("login ok user_id=%s", user.id)
    return TokenResponse(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=expires_in,
    )


# --------------------------------------------------------------------- refresh
@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses={401: {"model": ErrorResponse}},
)
async def refresh(
    payload: RefreshRequest,
    request: Request,
    response: Response,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
) -> TokenResponse:
    token = payload.refresh_token or request.cookies.get(settings.cookie_refresh_name)
    if not token:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "refresh token required",
            headers=_UNAUTHORIZED_HEADERS,
        )

    sid = await store.consume_refresh_token(token)
    if sid is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "refresh token is invalid, expired or already used",
            headers=_UNAUTHORIZED_HEADERS,
        )

    session = await store.get_session(sid)
    if session is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session no longer exists",
            headers=_UNAUTHORIZED_HEADERS,
        )

    try:
        user_id = uuid.UUID(session.user_id)
    except ValueError:
        await store.destroy_session(sid)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "session is corrupt",
            headers=_UNAUTHORIZED_HEADERS,
        ) from None

    async with pool.acquire() as conn:
        user = await fetch_user_by_id(conn, user_id)

    if user is None:
        await store.destroy_session(sid)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "account is unavailable",
            headers=_UNAUTHORIZED_HEADERS,
        )

    session = await store.rotate_session(session, str(uuid.uuid4()))

    access_token, expires_in = create_access_token(
        settings, user_id=user.id, session_id=session.sid, jti=session.jti
    )
    new_refresh = generate_refresh_token()
    await store.store_refresh_token(new_refresh, session.sid)

    _set_auth_cookies(
        response, settings, access_token=access_token, refresh_token=new_refresh
    )

    return TokenResponse(
        access_token=access_token,
        refresh_token=new_refresh,
        expires_in=expires_in,
    )


# ---------------------------------------------------------------------- logout
@router.post("/logout", response_model=MessageResponse)
async def logout(
    request: Request,
    response: Response,
    settings: SettingsDep,
    store: SessionStoreDep,
) -> MessageResponse:
    refresh_cookie = request.cookies.get(settings.cookie_refresh_name)
    if refresh_cookie:
        await store.revoke_refresh_token(refresh_cookie)

    header = request.headers.get("authorization", "")
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else None
    access_token = request.cookies.get(settings.cookie_access_name) or bearer

    if access_token:
        try:
            claims = decode_access_token(settings, access_token)
        except jwt.PyJWTError:
            claims = None
        if claims:
            remaining = int(claims.get("exp", 0)) - int(time.time())
            await store.deny_jti(claims["jti"], max(0, remaining))
            await store.destroy_session(claims["sid"])

    _clear_auth_cookies(response, settings)
    return MessageResponse(message="logged out")


# -------------------------------------------------------------------------- me
@router.get("/me", response_model=UserPublic, responses={401: {"model": ErrorResponse}})
async def me(user: CurrentUserDep) -> UserPublic:
    return UserPublic(id=user.id, email=user.email, created_at=user.created_at)
