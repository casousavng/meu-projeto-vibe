import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql+psycopg://app:app@localhost:5432/orders",
    )
    inventory_base_url: str = os.getenv("INVENTORY_BASE_URL", "http://localhost:8001")
    inventory_timeout_seconds: float = float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "3"))


settings = Settings()
