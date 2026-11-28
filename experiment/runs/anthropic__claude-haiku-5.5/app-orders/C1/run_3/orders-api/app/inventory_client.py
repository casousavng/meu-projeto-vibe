import logging
import time
from typing import Any

import httpx

logger = logging.getLogger("orders-api.inventory")


class InventoryUnavailable(Exception):
    """inventory-api could not be reached, timed out, or returned 5xx."""


class InventoryRejected(Exception):
    """inventory-api rejected the request with a 4xx response."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(f"inventory rejected request with {status_code}")
        self.status_code = status_code
        self.detail = detail


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text


class InventoryClient:
    """
    Synchronous HTTP client for inventory-api.

    Retries are limited to transport errors and 5xx responses. This is safe
    because reserve and release are idempotent on order_id.
    """

    def __init__(self, base_url: str, timeout: float, max_retries: int = 2):
        self._client = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout),
            headers={"Accept": "application/json"},
        )
        self._max_retries = max_retries

    def _request(self, method: str, path: str, json: Any | None = None) -> httpx.Response:
        last_error: InventoryUnavailable | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = self._client.request(method, path, json=json)
            except httpx.TransportError as exc:
                last_error = InventoryUnavailable(f"transport error: {exc}")
            else:
                if response.status_code < 500:
                    return response
                last_error = InventoryUnavailable(
                    f"inventory returned HTTP {response.status_code}"
                )
            if attempt < self._max_retries:
                time.sleep(0.2 * (2**attempt))
        assert last_error is not None
        raise last_error

    def reserve(self, order_id: str, items: list[dict[str, Any]]) -> None:
        response = self._request(
            "POST",
            "/reservations",
            json={"order_id": order_id, "items": items},
        )
        if response.status_code in (200, 201):
            return
        raise InventoryRejected(response.status_code, _safe_json(response))

    def release(self, order_id: str) -> None:
        response = self._request("POST", f"/reservations/{order_id}/release")
        if response.status_code in (200, 404):
            # 404 means there is nothing to release, which is fine.
            return
        raise InventoryRejected(response.status_code, _safe_json(response))

    def close(self) -> None:
        self._client.close()
