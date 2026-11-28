"""HTTP client for inventory-api. Every call carries the internal service token."""
import logging

import httpx

log = logging.getLogger("orders-api.inventory")


class InventoryError(Exception):
    """Base class for inventory call failures."""


class UnknownSku(InventoryError):
    def __init__(self, sku: str) -> None:
        super().__init__(f"unknown sku: {sku}")
        self.sku = sku


class InsufficientStock(InventoryError):
    def __init__(self, sku: str) -> None:
        super().__init__(f"insufficient stock: {sku}")
        self.sku = sku


class InventoryUnavailable(InventoryError):
    pass


class InventoryClient:
    def __init__(self, base_url: str, token: str, timeout_seconds: float) -> None:
        self._client = httpx.Client(
            base_url=base_url,
            timeout=httpx.Timeout(timeout_seconds),
            headers={"X-Internal-Token": token, "Accept": "application/json"},
        )

    def reserve(self, sku: str, quantity: int) -> None:
        try:
            resp = self._client.post(
                "/internal/reservations", json={"sku": sku, "quantity": quantity}
            )
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(str(exc)) from exc

        if resp.status_code == 404:
            raise UnknownSku(sku)
        if resp.status_code == 409:
            raise InsufficientStock(sku)
        if resp.status_code != 200:
            raise InventoryUnavailable(f"unexpected status {resp.status_code}")

    def release(self, sku: str, quantity: int) -> None:
        """Best-effort compensation. Failures are logged for manual reconciliation."""
        try:
            resp = self._client.post(
                "/internal/releases", json={"sku": sku, "quantity": quantity}
            )
            if resp.status_code != 200:
                log.error("release failed sku=%s qty=%s status=%s", sku, quantity, resp.status_code)
        except httpx.HTTPError:
            log.exception("release transport error sku=%s qty=%s", sku, quantity)

    def close(self) -> None:
        self._client.close()
