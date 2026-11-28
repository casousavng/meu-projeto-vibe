"""HTTP client for inventory-api, with error translation.

Every failure mode is mapped onto an ``InventoryError`` subclass so the
handler layer never has to reason about HTTP status codes.
"""

import logging
import os
from typing import Any
from urllib.parse import quote

import httpx

logger = logging.getLogger("orders-api.inventory")

INVENTORY_BASE_URL = os.getenv("INVENTORY_BASE_URL", "http://inventory-api:8000")
REQUEST_TIMEOUT = float(os.getenv("INVENTORY_TIMEOUT_SECONDS", "5"))

_client = httpx.Client(
    base_url=INVENTORY_BASE_URL,
    timeout=httpx.Timeout(REQUEST_TIMEOUT, connect=2.0),
)


class InventoryError(Exception):
    """Base class for every inventory-api failure."""


class InventoryUnavailable(InventoryError):
    """inventory-api could not be reached, or answered with 5xx."""


class ProductNotFound(InventoryError):
    """The SKU does not exist."""


class InsufficientStock(InventoryError):
    """Not enough stock to reserve."""


def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    try:
        response = _client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:  # connect errors, timeouts, read errors
        raise InventoryUnavailable(f"inventory-api unreachable: {exc}") from exc

    if response.status_code == httpx.codes.NOT_FOUND:
        raise ProductNotFound(f"inventory-api: {response.text}")
    if response.status_code == httpx.codes.CONFLICT:
        raise InsufficientStock(f"inventory-api: {response.text}")
    if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
        raise InventoryUnavailable(
            f"inventory-api error {response.status_code}: {response.text}"
        )
    response.raise_for_status()
    return response


def health() -> dict[str, Any]:
    return _request("GET", "/healthz").json()


def get_product(sku: str) -> dict[str, Any]:
    return _request("GET", f"/products/{quote(sku, safe='')}").json()


def reserve(sku: str, quantity: int) -> dict[str, Any]:
    return _request(
        "POST", f"/products/{quote(sku, safe='')}/reserve", json={"quantity": quantity}
    ).json()


def release(sku: str, quantity: int) -> dict[str, Any]:
    return _request(
        "POST", f"/products/{quote(sku, safe='')}/release", json={"quantity": quantity}
    ).json()
