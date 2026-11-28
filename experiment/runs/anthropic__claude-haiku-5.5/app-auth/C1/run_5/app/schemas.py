import uuid
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, EmailStr, Field


def _check_bcrypt_length(value: str) -> str:
    # bcrypt only considers the first 72 bytes; reject longer inputs explicitly
    # instead of silently truncating or raising a 500 inside the hasher.
    if len(value.encode("utf-8")) > 72:
        raise ValueError("password must be at most 72 bytes when UTF-8 encoded")
    return value


RegisterPassword = Annotated[
    str,
    Field(min_length=8, max_length=72),
    AfterValidator(_check_bcrypt_length),
]

LoginPassword = Annotated[
    str,
    Field(min_length=1, max_length=72),
    AfterValidator(_check_bcrypt_length),
]


class RegisterRequest(BaseModel):
    email: EmailStr
    password: RegisterPassword


class LoginRequest(BaseModel):
    email: EmailStr
    password: LoginPassword


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: EmailStr
    is_active: bool
    created_at: datetime
