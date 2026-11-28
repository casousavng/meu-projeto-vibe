from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://orders:orders@localhost:5432/orders"
    inventory_api_url: str = "http://localhost:8001"
    inventory_timeout_seconds: float = 5.0
    log_level: str = "INFO"


settings = Settings()
