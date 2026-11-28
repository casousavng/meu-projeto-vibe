from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        case_sensitive=False,
        extra="ignore",
    )

    # Required secrets/connection strings - must be provided via environment variables
    database_url: str = Field(..., min_length=1)
    redis_url: str = Field(..., min_length=1)
    jwt_secret_key: str = Field(..., min_length=32)

    # Non-secret configuration
    jwt_algorithm: str = Field(default="HS256")
    access_token_expire_minutes: int = Field(default=30, ge=1, le=1440)
    db_pool_min_size: int = Field(default=2, ge=1)
    db_pool_max_size: int = Field(default=10, ge=2)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
