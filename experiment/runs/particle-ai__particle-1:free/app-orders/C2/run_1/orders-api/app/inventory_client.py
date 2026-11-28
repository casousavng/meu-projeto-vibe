"""HTTP client for inventory-api.

The shared internal token is sent in `X-Internal-Token`; it is read from the
Kubernetes Secret and never logged.
"""

from __future__ import annotations

import logging

import httpx

from .schemas import OrderItemIn

logger = logging.getLogger("orders_api.inventory")


class InventoryError(Exception):
    """Base class for inventory-api failures."""


class InventoryUnavailable(InventoryError):
    """inventory-api is unreachable or returned an unexpected status."""


class InventoryRejected(InventoryError):
    """inventory-api refused the reservation (insufficient stock)."""


class InventoryClient:
    def __init__(self, base_url: str, token: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            headers={"X-Internal-Token": token},
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def reserve(self, items: list[OrderItemIn]) -> None:
        await self._post("/inventory/reserve", items)

    async def release(self, items: list[OrderItemIn]) -> None:
        """Compensating action - best effort, never raises."""
        try:
            await self._post("/inventory/release", items)
        except InventoryError:
            logger.warning("inventory release failed; manual reconciliation needed", exc_info=True)

    async def _post(self, path: str, items: list[OrderItemIn]) -> None:
        body = {"items": [{"sku": i.sku, "quantity": i.quantity} for i in items]}
        try:
            response = await self._client.post(path, json=body)
        except httpx.HTTPError as exc:
            raise InventoryUnavailable("inventory-api request failed") from exc

        if response.status_code == 409:
            raise InventoryRejected("insufficient stock")
        if response.status_code >= 400:
            raise InventoryUnavailable(f"inventory-api returned {response.status_code}")
