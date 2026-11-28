import logging

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import cache
from app.config import get_settings
from app.database import DbSession
from app.dependencies import CurrentUser
from app.models import User
from app.schemas import LoginRequest, RegisterRequest, TokenResponse, UserOut
from app.security import DUMMY_HASH, generate_token, hash_password, verify_password

logger = logging.getLogger(__name__)
router = APIRouter()
settings = get_settings()


def _invalid_credentials() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid email or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
async def register(body: RegisterRequest, db: DbSession) -> UserOut:
    email = str(body.email).lower()
    user = User(email=email, hashed_password=await hash_password(body.password))
    db.add(user)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Email already registered",
        )
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/login", response_model=TokenResponse)
async def login(body: LoginRequest, db: DbSession) -> TokenResponse:
    email = str(body.email).lower()
    result = await db.execute(select(User).where(User.email == email))
    user = result.scalar_one_or_none()

    if user is None:
        # Burn comparable CPU time to avoid revealing which emails exist.
        await verify_password(body.password, DUMMY_HASH)
        raise _invalid_credentials()

    password_ok = await verify_password(body.password, user.hashed_password)
    if not password_ok or not user.is_active:
        raise _invalid_credentials()

    token = generate_token()
    await cache.store_session(token, str(user.id), settings.session_ttl_seconds)
    logger.info("login user_id=%s", user.id)

    return TokenResponse(access_token=token, expires_in=settings.session_ttl_seconds)


@router.get("/me", response_model=UserOut)
async def me(current_user: CurrentUser) -> UserOut:
    return current_user
