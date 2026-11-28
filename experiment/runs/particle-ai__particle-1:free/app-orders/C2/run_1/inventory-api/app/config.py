"""Configuration for inventory-api.

`database_url` and `internal_api_token` have no defaults: a missing Secret
crashes the pod at startup rather than degrading to an insecure default.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,
        extra="ignore",
        case_sensitive=False,
    )

    # Injected from Secret `app-secrets` key `inventory-database-url`
    database_url: str
    # Injected from Secret `app-secrets` key `internal-api-token`
    internal_api_token: str

    log_level: str = "INFO"


settings = Settings()
