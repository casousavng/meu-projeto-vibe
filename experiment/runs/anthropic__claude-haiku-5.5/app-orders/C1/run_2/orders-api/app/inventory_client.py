from typing import Any

import httpx


class InventoryError(Exception):
    """Base class for inventory interaction failures."""


class InsufficientStock(InventoryError):
    def __init__(self, detail: Any):
        super().__init__("insufficient stock")
        self.detail = detail


class InventoryRejected(InventoryError):
    """Inventory returned a 4xx other than 409 (e.g. unknown SKU, bad payload)."""

    def __init__(self, status_code: int, detail: Any):
        super().__init__(f"inventory rejected request ({status_code})")
        self.status_code = status_code
        self.detail = detail


class InventoryUnavailable(InventoryError):
    """Network error, timeout, or 5xx from inventory-api."""


def _extract_detail(resp: httpx.Response) -> Any:
    try:
        return resp.json().get("detail", resp.text)
    except ValueError:
        return resp.text


class InventoryClient:
    def __init__(self, base_url: str, timeout_seconds: float = 3.0):
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout_seconds),
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
        )

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, json: Any = None) -> httpx.Response:
        try:
            return self._http.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise InventoryUnavailable(str(exc)) from exc

    def reserve(self, reservation_id: str, items: list[dict]) -> None:
        resp = self._request(
            "POST",
            "/reservations",
            json={"reservation_id": reservation_id, "items": items},
        )
        if resp.status_code in (200, 201):
            return
        detail = _extract_detail(resp)
        if resp.status_code == 409:
            raise InsufficientStock(detail)
        if 400 <= resp.status_code < 500:
            raise InventoryRejected(resp.status_code, detail)
        raise InventoryUnavailable(f"inventory returned {resp.status_code}")

    def release(self, reservation_id: str) -> None:
        resp = self._request("POST", f"/reservations/{reservation_id}/release")
        if resp.status_code in (200, 404):  # 404: nothing was reserved -> no-op
            return
        raise InventoryUnavailable(f"release returned {resp.status_code}")
