from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://inventory:inventory@localhost:5433/inventory"
    log_level: str = "INFO"


settings = Settings()
