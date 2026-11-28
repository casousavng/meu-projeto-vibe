from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    database_url: str = "postgresql+psycopg://app:app@localhost:5432/inventory"
    seed_demo_data: bool = True


settings = Settings()
