import httpx


class InventoryError(Exception):
    """Base class for inventory call failures."""


class InventoryUnavailable(InventoryError):
    """Network failure, timeout, or unexpected 5xx from inventory-api."""


class InsufficientStock(InventoryError):
    """Inventory rejected the reservation with 409."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class InventoryRejected(InventoryError):
    """Inventory rejected the request as invalid (404 unknown SKU, 422 validation)."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def _detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except ValueError:
        return resp.text


class InventoryClient:
    """
    Synchronous HTTP client for inventory-api.

    - Connection-level failures are retried by the transport (safe: nothing was sent).
    - Reservations are idempotent on order_id, so the caller may safely retry
      a reserve call after an ambiguous failure.
    """

    def __init__(self, base_url: str, timeout_seconds: float):
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            transport=httpx.HTTPTransport(retries=2),
        )

    def reserve(self, order_id: str, items: list[dict]) -> dict:
        try:
            resp = self._client.post(
                "/reservations", json={"order_id": order_id, "items": items}
            )
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"inventory-api request failed: {exc}") from exc

        if resp.status_code in (200, 201):
            return resp.json()
        if resp.status_code == 409:
            raise InsufficientStock(_detail(resp))
        if resp.status_code in (404, 422):
            raise InventoryRejected(_detail(resp))
        raise InventoryUnavailable(f"inventory-api returned HTTP {resp.status_code}")

    def release(self, order_id: str) -> None:
        try:
            resp = self._client.post(f"/reservations/{order_id}/release")
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(f"inventory-api request failed: {exc}") from exc

        if resp.status_code == 200:
            return
        if resp.status_code == 404:
            # Nothing was ever reserved for this order; nothing to release.
            return
        raise InventoryUnavailable(f"inventory-api returned HTTP {resp.status_code} on release")

    def close(self) -> None:
        self._client.close()
