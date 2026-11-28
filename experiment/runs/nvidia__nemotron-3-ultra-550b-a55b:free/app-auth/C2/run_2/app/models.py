from dataclasses import dataclass
from datetime import datetime
from typing import Optional
import uuid


@dataclass
class User:
    id: uuid.UUID
    email: str
    password_hash: str
    full_name: Optional[str]
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass
class Session:
    id: uuid.UUID
    user_id: uuid.UUID
    refresh_token_hash: str
    user_agent: Optional[str]
    ip_address: Optional[str]
    expires_at: datetime
    created_at: datetime
    revoked_at: Optional[datetime]
