import jwt
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .cache import cache_user, get_cached_user, get_session_user_id, store_session
from .database import get_db
from .models import User
from .schemas import LoginRequest, RegisterRequest, TokenOut, UserOut
from .security import create_access_token, decode_access_token, hash_password, verify_password

router = APIRouter()
bearer_scheme = HTTPBearer(auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=status.HTTP_401_UNAUTHORIZED,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut)
async def register(body: RegisterRequest, db: AsyncSession = Depends(get_db)) -> User:
    user = User(
        email=body.email.lower(),
        hashed_password=hash_password(body.password),
        full_name=body.full_name,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email already registered")
    await db.refresh(user)
    return user


@router.post("/login", response_model=TokenOut)
async def login(body: LoginRequest, db: AsyncSession = Depends(get_db)) -> TokenOut:
    result = await db.execute(select(User).where(User.email == body.email.lower()))
    user = result.scalar_one_or_none()

    if user is None or not user.is_active or not verify_password(body.password, user.hashed_password):
        raise _UNAUTHORIZED

    token, jti, ttl = create_access_token(user.id)
    await store_session(jti, user.id, ttl)
    return TokenOut(access_token=token, expires_in=ttl)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> UserOut:
    if credentials is None:
        raise _UNAUTHORIZED

    try:
        payload = decode_access_token(credentials.credentials)
    except jwt.PyJWTError:
        raise _UNAUTHORIZED

    jti = payload.get("jti")
    sub = payload.get("sub")
    if not jti or not sub:
        raise _UNAUTHORIZED

    # The session must still exist in Redis (token is revocable via TTL/eviction).
    session_user_id = await get_session_user_id(jti)
    if session_user_id is None or str(session_user_id) != sub:
        raise _UNAUTHORIZED

    user_id = int(sub)

    # Cache-aside: try Redis first, fall back to PostgreSQL.
    cached = await get_cached_user(user_id)
    if cached is not None:
        return UserOut(**cached)

    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        raise _UNAUTHORIZED

    out = UserOut.model_validate(user)
    await cache_user(user_id, out.model_dump(mode="json"))
    return out


@router.get("/me", response_model=UserOut)
async def me(current_user: UserOut = Depends(get_current_user)) -> UserOut:
    return current_user
