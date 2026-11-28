from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "auth-service"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://auth:auth@localhost:5432/auth"
    redis_url: str = "redis://localhost:6379/0"

    # Required: must be supplied via environment / secret store.
    jwt_secret: str = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "auth-service"
    access_token_ttl_minutes: int = 60

    user_cache_ttl_seconds: int = 60
    # Set to False in production and run migrations (e.g. Alembic) as a separate Job.
    auto_create_tables: bool = True


settings = Settings()
