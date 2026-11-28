from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://shop:shop@localhost:5432/orders"
    inventory_base_url: str = "http://localhost:8001"
    inventory_timeout_seconds: float = 3.0


settings = Settings()
