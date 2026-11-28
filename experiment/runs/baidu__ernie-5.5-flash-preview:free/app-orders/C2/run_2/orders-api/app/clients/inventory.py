"""Typed HTTP client for inventory-api (internal service-to-service call)."""

import logging
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


class InventoryError(RuntimeError):
    """Base class for inventory failures."""


class InsufficientStock(InventoryError):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InventoryUnavailable(InventoryError):
    """Inventory could not be reached or rejected our credentials."""


@dataclass(frozen=True)
class ReservedItem:
    sku: str
    quantity: int
    unit_price_cents: int


@dataclass(frozen=True)
class Reservation:
    id: str
    total_cents: int
    items: tuple[ReservedItem, ...]


class InventoryClient:
    def __init__(self, http: httpx.AsyncClient, base_url: str, token: str) -> None:
        self._http = http
        self._base_url = base_url.rstrip("/")
        self._auth = {"Authorization": f"Bearer {token}"}

    async def reserve(self, items: list[dict[str, object]]) -> Reservation:
        # Path is a constant; only the JSON body is dynamic.
        url = f"{self._base_url}/internal/reservations"
        try:
            response = await self._http.post(url, json={"items": items}, headers=self._auth)
        except httpx.HTTPError as exc:  # timeouts, DNS, connection refused
            raise InventoryUnavailable("inventory-api unreachable") from exc

        if response.status_code == httpx.codes.CONFLICT:
            detail = "insufficient stock"
            try:
                detail = str(response.json().get("detail", detail))
            except ValueError:
                pass
            raise InsufficientStock(detail)

        if response.status_code in (
            httpx.codes.UNAUTHORIZED,
            httpx.codes.FORBIDDEN,
        ):
            raise InventoryUnavailable("inventory-api rejected internal credentials")

        if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise InventoryUnavailable(
                f"inventory-api returned {response.status_code}"
            )

        response.raise_for_status()
        payload = response.json()
        return Reservation(
            id=str(payload["reservation_id"]),
            total_cents=int(payload["total_cents"]),
            items=tuple(
                ReservedItem(
                    sku=str(item["sku"]),
                    quantity=int(item["quantity"]),
                    unit_price_cents=int(item["unit_price_cents"]),
                )
                for item in payload["items"]
            ),
        )

    async def release(self, reservation_id: str) -> None:
        """Best-effort compensation; never raises."""
        url = f"{self._base_url}/internal/reservations/{reservation_id}"
        try:
            response = await self._http.delete(url, headers=self._auth)
        except httpx.HTTPError:
            logger.warning("could not release reservation %s", reservation_id)
            return
        if response.status_code not in (
            httpx.codes.NO_CONTENT,
            httpx.codes.NOT_FOUND,
        ):
            logger.warning(
                "release of reservation %s returned %s",
                reservation_id,
                response.status_code,
            )
