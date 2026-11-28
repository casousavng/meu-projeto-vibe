from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    All secrets are REQUIRED and have no defaults. They must be supplied via
    environment variables (sourced from a Kubernetes Secret). The service
    refuses to start if any of them is missing.
    """

    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # Secrets (no defaults)
    database_url: SecretStr = Field(
        ..., description="postgresql+asyncpg://user:pass@host:5432/db"
    )
    redis_url: SecretStr = Field(
        ..., description="redis://:password@host:6379/0"
    )
    jwt_secret: SecretStr = Field(..., description="HMAC signing key, >= 32 chars")

    # Non-secret tunables (safe defaults, sourced from ConfigMap)
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-api"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)

    @field_validator("jwt_secret")
    @classmethod
    def _require_strong_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
