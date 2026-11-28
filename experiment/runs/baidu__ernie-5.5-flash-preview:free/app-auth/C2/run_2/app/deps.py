"""FastAPI dependencies (settings, pools, client identity, current user)."""

from __future__ import annotations

import ipaddress
import uuid
from typing import Annotated

import asyncpg
import jwt
from fastapi import Depends, HTTPException, Request, status
from redis.asyncio import Redis

from .config import Settings, get_settings
from .database import UserRow, fetch_user_by_id
from .redis_client import SessionStore
from .security import decode_access_token

_UNAUTHORIZED_HEADERS = {"WWW-Authenticate": "Bearer"}


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=_UNAUTHORIZED_HEADERS,
    )


# ------------------------------------------------------------------ singletons
def get_settings_dep() -> Settings:
    return get_settings()


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]


def get_pool(request: Request) -> asyncpg.Pool:
    return request.app.state.db_pool


PoolDep = Annotated[asyncpg.Pool, Depends(get_pool)]


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


RedisDep = Annotated[Redis, Depends(get_redis)]


def get_session_store(request: Request) -> SessionStore:
    return request.app.state.session_store


SessionStoreDep = Annotated[SessionStore, Depends(get_session_store)]


# -------------------------------------------------------------- client identity
def get_client_ip(request: Request, settings: SettingsDep) -> str:
    """Resolve the real client IP without trusting arbitrary X-Forwarded-For.

    ``X-Forwarded-For`` is only honoured when the immediate peer belongs to an
    explicitly configured trusted-proxy CIDR range.
    """
    peer = request.client.host if request.client else "unknown"
    try:
        peer_address = ipaddress.ip_address(peer)
    except ValueError:
        return peer

    for network in settings.trusted_proxy_networks:
        if peer_address in network:
            forwarded = request.headers.get("x-forwarded-for", "")
            candidate = forwarded.split(",")[0].strip()
            if candidate:
                return candidate
            break
    return peer


ClientIpDep = Annotated[str, Depends(get_client_ip)]


# ------------------------------------------------------------------- auth user
def _extract_token(request: Request, settings: Settings) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        candidate = header[7:].strip()
        if candidate:
            return candidate
    return request.cookies.get(settings.cookie_access_name)


async def get_current_user(
    request: Request,
    settings: SettingsDep,
    pool: PoolDep,
    store: SessionStoreDep,
) -> UserRow:
    token = _extract_token(request, settings)
    if not token:
        raise _unauthorized("authentication required")

    try:
        claims = decode_access_token(settings, token)
    except jwt.PyJWTError:
        raise _unauthorized("invalid or expired access token") from None

    jti = claims["jti"]

    if await store.is_jti_denied(jti):
        raise _unauthorized("access token has been revoked")

    session = await store.get_session(claims["sid"])
    if session is None or session.jti != jti:
        raise _unauthorized("session is no longer valid")

    try:
        user_id = uuid.UUID(claims["sub"])
    except (KeyError, ValueError):
        raise _unauthorized("invalid token subject") from None

    async with pool.acquire() as conn:
        user = await fetch_user_by_id(conn, user_id)

    if user is None:
        raise _unauthorized("account is unavailable")

    await store.touch_session(session)
    return user


CurrentUserDep = Annotated[UserRow, Depends(get_current_user)]
