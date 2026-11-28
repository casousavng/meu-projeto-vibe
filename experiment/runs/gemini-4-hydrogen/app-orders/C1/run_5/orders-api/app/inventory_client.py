from decimal import Decimal

import httpx
from fastapi import HTTPException, status

from app.config import settings


class InventoryClient:
    def __init__(self, base_url: str, timeout: float) -> None:
        self._client = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout)

    async def close(self) -> None:
        await self._client.aclose()

    async def reserve_stock(self, sku: str, quantity: int) -> Decimal:
        try:
            response = await self._client.post(
                f"/items/{sku}/reserve",
                json={"quantity": quantity},
            )
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Inventory service unavailable: {exc}",
            ) from exc

        if response.status_code == status.HTTP_404_NOT_FOUND:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"SKU '{sku}' not found in inventory",
            )
        if response.status_code == status.HTTP_409_CONFLICT:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=response.json().get("detail", "Insufficient inventory"),
            )
        if response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Unexpected error from inventory service",
            )

        data = response.json()
        return Decimal(str(data["unit_price"]))

    async def release_stock(self, sku: str, quantity: int) -> None:
        try:
            await self._client.post(
                f"/items/{sku}/release",
                json={"quantity": quantity},
            )
        except httpx.RequestError:
            pass


inventory_client = InventoryClient(
    base_url=settings.inventory_api_url,
    timeout=settings.http_timeout_seconds,
)
