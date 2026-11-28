"""Thin async HTTP client for inventory-api with retries and typed errors."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .config import settings

logger = logging.getLogger(__name__)

_RETRYABLE = (
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.PoolTimeout,
    httpx.RemoteProtocolError,
)


class InventoryError(Exception):
    """Base class for inventory-api failures."""


class InventoryUnavailable(InventoryError):
    """inventory-api could not be reached or returned a 5xx."""


class InventoryRejected(InventoryError):
    """inventory-api refused the operation (unknown SKU, insufficient stock)."""


class InventoryClient:
    def __init__(self, base_url: str, timeout: float, retries: int) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._retries = max(1, retries)
        self._client: httpx.AsyncClient | None = None

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(self._timeout),
            headers={"user-agent": "orders-api/1.0"},
        )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> httpx.Response:
        if self._client is None:
            raise InventoryUnavailable("inventory client is not started")

        last_error: Exception | None = None
        for attempt in range(1, self._retries + 1):
            try:
                response = await self._client.request(method, path, json=payload)
            except _RETRYABLE as exc:
                last_error = exc
                logger.warning(
                    "inventory-api %s %s failed (attempt %d/%d): %s",
                    method, path, attempt, self._retries, exc,
                )
            else:
                if response.status_code < 500:
                    return response
                last_error = InventoryUnavailable(
                    f"inventory-api returned {response.status_code}"
                )
                logger.warning(
                    "inventory-api %s %s returned %d (attempt %d/%d)",
                    method, path, response.status_code, attempt, self._retries,
                )
            if attempt < self._retries:
                await asyncio.sleep(0.2 * (2 ** (attempt - 1)))

        raise InventoryUnavailable(
            f"inventory-api unreachable after {self._retries} attempts: {last_error}"
        )

    async def reserve(self, sku: str, quantity: int, order_id: str) -> dict[str, Any]:
        response = await self._request(
            "POST", f"/items/{sku}/reserve", {"order_id": order_id, "quantity": quantity}
        )
        if response.status_code == 404:
            raise InventoryRejected(f"unknown sku '{sku}'")
        if response.status_code == 409:
            raise InventoryRejected(f"insufficient stock for sku '{sku}'")
        if response.status_code >= 400:
            raise InventoryUnavailable(
                f"unexpected status {response.status_code} reserving sku '{sku}'"
            )
        return response.json()

    async def release(self, sku: str, quantity: int, order_id: str) -> dict[str, Any]:
        response = await self._request(
            "POST", f"/items/{sku}/release", {"order_id": order_id, "quantity": quantity}
        )
        if response.status_code == 404:
            raise InventoryRejected(f"no reservation for sku '{sku}'")
        if response.status_code >= 400:
            raise InventoryUnavailable(
                f"unexpected status {response.status_code} releasing sku '{sku}'"
            )
        return response.json()


inventory_client = InventoryClient(
    base_url=settings.inventory_api_url,
    timeout=settings.inventory_api_timeout,
    retries=settings.inventory_api_retries,
)
