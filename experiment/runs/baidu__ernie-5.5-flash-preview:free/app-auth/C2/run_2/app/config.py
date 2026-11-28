"""Runtime configuration.

Every secret is read from the process environment.  Kubernetes injects those
variables from a ``Secret`` object (see ``k8s/secret.example.yaml``).

There are intentionally **no default values** for secret settings: if one is
missing or malformed the process raises at start-up instead of silently falling
back to a well-known credential.
"""

from __future__ import annotations

from functools import lru_cache
from ipaddress import ip_network
from typing import Literal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        case_sensitive=False,
        extra="ignore",
        env_file=None,  # never read a .env file
    )

    # ---------------------------------------------------------------- non-secret
    app_env: Literal["production", "staging", "development"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    allowed_origins: str = Field(default="")
    trusted_proxies: str = Field(default="")

    # ------------------------------------------------------------------- secrets
    database_url: str = Field(min_length=25)
    redis_url: str = Field(min_length=12)
    jwt_private_key_pem: str = Field(min_length=64)
    jwt_public_key_pem: str = Field(min_length=64)

    # -------------------------------------------------------------------- tokens
    jwt_algorithm: Literal["ES256"] = "ES256"
    jwt_issuer: str = Field(default="auth-service", min_length=1, max_length=64)
    jwt_audience: str = Field(default="auth-service", min_length=1, max_length=64)
    access_token_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    refresh_token_ttl_seconds: int = Field(default=86400, ge=300, le=2_592_000)

    # -------------------------------------------------------------------- cookies
    cookie_access_name: str = Field(default="__Host-auth_at", min_length=1, max_length=64)
    cookie_refresh_name: str = Field(default="__Host-auth_rt", min_length=1, max_length=64)
    cookie_secure: bool = True
    cookie_samesite: Literal["strict", "lax", "none"] = "strict"

    # ------------------------------------------------------------------ db pool
    db_pool_min_size: int = Field(default=2, ge=1, le=20)
    db_pool_max_size: int = Field(default=10, ge=1, le=50)

    # --------------------------------------------------------------- validators
    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        if not value.startswith(("postgresql://", "postgres://")):
            raise ValueError("DATABASE_URL must use the postgresql:// scheme")
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str) -> str:
        if not value.startswith(("redis://", "rediss://")):
            raise ValueError("REDIS_URL must use the redis:// or rediss:// scheme")
        return value

    @field_validator("jwt_private_key_pem", "jwt_public_key_pem")
    @classmethod
    def _check_pem(cls, value: str) -> str:
        if "-----BEGIN" not in value or "-----END" not in value:
            raise ValueError("expected a PEM-encoded key")
        return value

    # ------------------------------------------------------------------ helpers
    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.allowed_origins.split(",") if origin.strip()]

    @property
    def trusted_proxy_networks(self) -> list[ip_network]:
        return [ip_network(entry.strip()) for entry in self.trusted_proxies.split(",") if entry.strip()]

    def validate_key_material(self) -> None:
        """Load the EC key pair once at start-up so bad config fails fast."""
        private = serialization.load_pem_private_key(
            self.jwt_private_key_pem.encode("utf-8"), password=None
        )
        public = serialization.load_pem_public_key(self.jwt_public_key_pem.encode("utf-8"))

        if not isinstance(private, ec.EllipticCurvePrivateKey):
            raise ValueError("JWT private key must be an elliptic-curve key")
        if not isinstance(public, ec.EllipticCurvePublicKey):
            raise ValueError("JWT public key must be an elliptic-curve key")
        if private.curve.name != "secp256r1":
            raise ValueError("JWT keys must use the P-256 curve (ES256)")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
