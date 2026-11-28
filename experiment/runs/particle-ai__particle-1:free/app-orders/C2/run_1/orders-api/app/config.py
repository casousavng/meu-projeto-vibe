"""Configuration for orders-api.

Every secret-bearing setting is REQUIRED (no defaults). If the Kubernetes
Secret is missing or mis-mounted the process fails fast at import time
instead of silently falling back to a default credential.
"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=None,          # never read a .env baked into the image
        extra="ignore",
        case_sensitive=False,
    )

    # Injected from Secret `app-secrets` key `orders-database-url`
    database_url: str
    # Injected from Secret `app-secrets` key `internal-api-token`
    inventory_api_token: str
    # Injected from ConfigMap `orders-api-config`
    inventory_api_url: str

    http_timeout_seconds: float = 5.0
    log_level: str = "INFO"


settings = Settings()
