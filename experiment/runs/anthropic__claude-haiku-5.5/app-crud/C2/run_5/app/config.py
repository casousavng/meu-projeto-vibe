"""Configuration loaded exclusively from environment variables.

No secret has a default value. Missing required settings cause the
process to fail fast at startup.
"""
import os

from sqlalchemy.engine import URL


def _required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def database_url() -> URL:
    # URL.create() escapes special characters in the password safely;
    # the credential is never concatenated into a string by hand.
    return URL.create(
        drivername="postgresql+psycopg",
        username=_required("DB_USER"),
        password=_required("DB_PASSWORD"),
        host=_required("DB_HOST"),
        port=int(os.environ.get("DB_PORT", "5432")),
        database=_required("DB_NAME"),
        # Default to verified TLS; can be overridden per environment.
        query={"sslmode": os.environ.get("DB_SSLMODE", "require")},
    )
