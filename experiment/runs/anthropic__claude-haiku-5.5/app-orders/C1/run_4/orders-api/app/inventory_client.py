import logging

import httpx

logger = logging.getLogger("orders-api.inventory")


class InventoryError(Exception):
    """Base class for failures talking to inventory-api."""


class InsufficientStock(InventoryError):
    """Inventory answered 409: not enough stock (business rejection)."""


class UnknownSku(InventoryError):
    """Inventory answered 404 for the SKU (business rejection)."""


class InventoryUnavailable(InventoryError):
    """Timeout, connection error, or 5xx from inventory-api (technical failure)."""


def _detail(resp: httpx.Response, default: str) -> str:
    try:
        return str(resp.json()["detail"])
    except Exception:
        return default


class InventoryClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        # Retries apply only to connection establishment, so a POST is never
        # replayed after a timeout that may have reached the server.
        self._http = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout),
            transport=httpx.HTTPTransport(retries=2),
            headers={"Accept": "application/json", "User-Agent": "orders-api/1.0"},
        )

    def reserve(self, reservation_id: str, sku: str, quantity: int) -> None:
        try:
            resp = self._http.post(
                "/v1/reservations",
                json={"reservation_id": reservation_id, "sku": sku, "quantity": quantity},
            )
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"reserve {sku}: {exc}") from exc

        if resp.status_code in (200, 201):
            return
        if resp.status_code == 409:
            raise InsufficientStock(_detail(resp, f"insufficient stock for {sku}"))
        if resp.status_code == 404:
            raise UnknownSku(f"unknown SKU {sku}")
        raise InventoryUnavailable(f"reserve {sku}: HTTP {resp.status_code}")

    def release(self, reservation_id: str) -> None:
        try:
            resp = self._http.delete(f"/v1/reservations/{reservation_id}")
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"release {reservation_id}: {exc}") from exc

        # 404 means there is nothing to release, which is fine.
        if resp.status_code in (204, 404):
            return
        raise InventoryUnavailable(f"release {reservation_id}: HTTP {resp.status_code}")

    def close(self) -> None:
        self._http.close()
