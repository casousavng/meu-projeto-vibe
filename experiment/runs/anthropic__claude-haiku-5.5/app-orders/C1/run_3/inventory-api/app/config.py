from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Populated from the DATABASE_URL environment variable in Kubernetes.
    database_url: str = "postgresql+psycopg://shop:shop@localhost:5432/inventory"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
