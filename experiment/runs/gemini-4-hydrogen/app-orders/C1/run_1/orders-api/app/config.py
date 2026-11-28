from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/orders_db"
    inventory_api_url: str = "http://localhost:8001"
    request_timeout_seconds: float = 5.0
    service_name: str = "orders-api"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
