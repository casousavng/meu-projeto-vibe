"""Runtime configuration. Everything comes from environment variables; nothing is defaulted for secrets."""
import os


class ConfigError(RuntimeError):
    pass


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise ConfigError(f"required environment variable {name} is not set")
    return value


class Settings:
    def __init__(self) -> None:
        self.db_host = _required("DB_HOST")
        self.db_port = int(os.environ.get("DB_PORT", "5432"))
        self.db_name = _required("DB_NAME")
        self.db_user = _required("DB_USER")
        self.db_password = _required("DB_PASSWORD")
        self.inventory_base_url = _required("INVENTORY_BASE_URL").rstrip("/")
        self.internal_api_token = _required("INTERNAL_API_TOKEN")
        self.inventory_timeout_seconds = float(
            os.environ.get("INVENTORY_TIMEOUT_SECONDS", "3")
        )
