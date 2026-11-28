from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=True)

    # PostgreSQL configuration (no default credentials)
    POSTGRES_HOST: str = Field(...)
    POSTGRES_PORT: int = Field(default=5432)
    POSTGRES_DB: str = Field(...)
    POSTGRES_USER: str = Field(...)
    POSTGRES_PASSWORD: str = Field(...)

    # Redis configuration (no default credentials)
    REDIS_HOST: str = Field(...)
    REDIS_PORT: int = Field(default=6379)
    REDIS_PASSWORD: str = Field(...)
    REDIS_SSL: bool = Field(default=False)

    # JWT configuration (no default secret)
    JWT_SECRET_KEY: str = Field(..., min_length=32)
    JWT_ALGORITHM: str = Field(default="HS256")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(default=30, ge=1, le=1440)


def get_settings() -> Settings:
    return Settings()
