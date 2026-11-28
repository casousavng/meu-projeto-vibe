import logging
import uuid
from typing import Any

import httpx

log = logging.getLogger("orders-api.inventory")


class InventoryUnavailable(Exception):
    """Inventory could not be reached, timed out, or returned a 5xx."""


class InsufficientStock(Exception):
    def __init__(self, detail: Any):
        super().__init__("insufficient stock")
        self.detail = detail


class InventoryClient:
    def __init__(self, base_url: str, timeout: float):
        self._http = httpx.Client(base_url=base_url, timeout=timeout)

    def close(self) -> None:
        self._http.close()

    def reserve(self, reservation_id: uuid.UUID, lines: list[dict]) -> None:
        payload = {"reservation_id": str(reservation_id), "items": lines}
        try:
            resp = self._http.post("/reservations", json=payload)
        except httpx.RequestError as exc:
            raise InventoryUnavailable(f"reserve request failed: {exc}") from exc

        if resp.status_code == 409:
            raise InsufficientStock(resp.json().get("detail"))
        if resp.status_code >= 500:
            raise InventoryUnavailable(f"reserve returned {resp.status_code}")
        resp.raise_for_status()  # unexpected 4xx -> surfaces as a bug

    def release_quietly(self, reservation_id: uuid.UUID) -> None:
        """Best-effort compensation. Release is idempotent, so it is safe
        even if the original reservation never landed."""
        try:
            resp = self._http.delete(f"/reservations/{reservation_id}")
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            log.error(
                "failed to release reservation %s; manual reconciliation required: %s",
                reservation_id,
                exc,
            )
