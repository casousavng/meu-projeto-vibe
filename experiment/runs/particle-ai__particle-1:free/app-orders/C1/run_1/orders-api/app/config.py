from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, overridable via environment variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    service_name: str = "orders-api"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://app:app@localhost:5432/orders"

    inventory_api_url: str = "http://localhost:8001"
    inventory_api_timeout: float = 5.0
    inventory_api_retries: int = 3


settings = Settings()
