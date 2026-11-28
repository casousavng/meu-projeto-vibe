"""HTTP client for inventory-api.

The shared bearer token is read from the environment (Kubernetes Secret) and
attached to every request. All network errors are normalised into
`InventoryError` so the caller can compensate (release reservations).
"""

from __future__ import annotations

import logging
from uuid import UUID

import httpx

from .config import Settings
from .schemas import ReservationResponse

logger = logging.getLogger("orders-api.inventory")


class InventoryError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class InventoryClient:
    def __init__(self, settings: Settings) -> None:
        self._client = httpx.AsyncClient(
            base_url=settings.inventory_api_base_url.rstrip("/"),
            timeout=httpx.Timeout(settings.inventory_request_timeout_seconds),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            headers={
                "Authorization": f"Bearer {settings.inventory_api_token}",
                "User-Agent": "orders-api/1.0",
            },
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def reserve(
        self, *, sku: str, quantity: int, idempotency_key: UUID
    ) -> ReservationResponse:
        try:
            response = await self._client.post(
                "/internal/reservations",
                json={
                    "sku": sku,
                    "quantity": quantity,
                    "idempotency_key": str(idempotency_key),
                },
            )
        except httpx.HTTPError as exc:
            raise InventoryError(f"inventory-api unreachable: {exc}") from exc

        if response.status_code == 409:
            raise InventoryError(f"insufficient stock for sku {sku}", status_code=409)
        if response.status_code == 401:
            raise InventoryError("inventory-api rejected the service token", status_code=401)
        if response.status_code >= 400:
            raise InventoryError(
                f"inventory-api returned {response.status_code}",
                status_code=response.status_code,
            )
        return ReservationResponse.model_validate(response.json())

    async def release(self, *, sku: str, idempotency_key: UUID) -> None:
        try:
            response = await self._client.post(
                "/internal/reservations/release",
                json={"sku": sku, "idempotency_key": str(idempotency_key)},
            )
        except httpx.HTTPError as exc:
            raise InventoryError(f"inventory-api unreachable: {exc}") from exc
        if response.status_code >= 400:
            raise InventoryError(
                f"inventory-api release failed with {response.status_code}",
                status_code=response.status_code,
            )
