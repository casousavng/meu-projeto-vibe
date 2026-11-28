from pydantic import BaseSettings, Field

class Settings(BaseSettings):
    db_host: str = Field(..., env="POSTGRES_HOST")
    db_port: int = Field(..., env="POSTGRES_PORT")
    db_user: str = Field(..., env="POSTGRES_USER")
    db_password: str = Field(..., env="POSTGRES_PASSWORD")
    db_name: str = Field(..., env="POSTGRES_DB")
    inventory_service_url: str = Field(..., env="INVENTORY_SERVICE_URL")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"

settings = Settings()
