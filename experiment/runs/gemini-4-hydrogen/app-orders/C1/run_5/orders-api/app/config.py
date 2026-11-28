from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "orders-api"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/orders"
    inventory_api_url: str = "http://inventory-api:8000"
    http_timeout_seconds: float = 5.0

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
