"""Application configuration loaded strictly from environment variables.

No secret has a default value: if DATABASE_URL, REDIS_URL or JWT_SECRET are
missing the process fails fast at startup.
"""
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(case_sensitive=True, extra="ignore")

    # Required — no defaults, must come from Kubernetes Secret / env.
    DATABASE_URL: str = Field(min_length=1)
    REDIS_URL: str = Field(min_length=1)
    JWT_SECRET: str = Field(min_length=32)

    # Non-secret tunables (safe defaults).
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_TTL_SECONDS: int = 900
    SESSION_TTL_SECONDS: int = 3600
    ARGON2_TIME_COST: int = 3
    ARGON2_MEMORY_COST: int = 65536
    ARGON2_PARALLELISM: int = 4


settings = Settings()
