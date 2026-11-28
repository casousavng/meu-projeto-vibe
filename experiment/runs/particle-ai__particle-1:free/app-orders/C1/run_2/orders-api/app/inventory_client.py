from typing import Any
from uuid import UUID

import httpx


class InventoryRejected(Exception):
    """inventory-api answered with a business-level rejection (404/409/422)."""

    def __init__(self, status_code: int, detail: Any) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"inventory rejected request ({status_code}): {detail}")


class InventoryUnavailable(Exception):
    """inventory-api could not be reached or returned an unexpected status."""


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text


class InventoryClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(timeout),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def reserve(self, order_id: UUID, items: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {
            "order_id": str(order_id),
            "items": [{"sku": i["sku"], "quantity": i["quantity"]} for i in items],
        }
        try:
            response = await self._client.post("/inventory/reservations", json=payload)
        except httpx.HTTPError as exc:  # connect/read/timeout errors
            raise InventoryUnavailable(str(exc)) from exc

        if response.status_code in (200, 201):
            return response.json()
        if response.status_code in (404, 409, 422):
            raise InventoryRejected(response.status_code, _safe_json(response))
        raise InventoryUnavailable(
            f"unexpected status {response.status_code}: {_safe_json(response)}"
        )

    async def release(self, order_id: UUID) -> None:
        """Best-effort compensation; never raises."""
        try:
            await self._client.delete(f"/inventory/reservations/{order_id}")
        except httpx.HTTPError:
            pass
