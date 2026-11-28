from functools import lru_cache

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    All secrets are REQUIRED and have no defaults. The process refuses to start
    if they are missing, so no hardcoded or default credentials can be used.
    """

    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # Secrets (injected from Kubernetes Secret via env vars)
    database_url: SecretStr
    redis_url: SecretStr
    jwt_secret: SecretStr

    # Non-secret configuration (injected from ConfigMap)
    jwt_issuer: str = "auth-service"
    jwt_audience: str = "auth-api"
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    db_pool_max_size: int = Field(default=10, ge=1, le=50)
    enable_docs: bool = False

    @field_validator("jwt_secret")
    @classmethod
    def _validate_jwt_secret_strength(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
