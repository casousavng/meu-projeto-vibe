from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "inventory-api"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/inventory"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
