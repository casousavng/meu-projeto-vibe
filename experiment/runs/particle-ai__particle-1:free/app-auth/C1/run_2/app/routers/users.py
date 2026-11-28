from typing import Annotated

from fastapi import APIRouter, Depends

from ..deps import get_current_user
from ..schemas import UserRead

router = APIRouter(tags=["users"])


@router.get("/me", response_model=UserRead, summary="Return the authenticated user")
async def read_me(current_user: Annotated[UserRead, Depends(get_current_user)]) -> UserRead:
    return current_user
