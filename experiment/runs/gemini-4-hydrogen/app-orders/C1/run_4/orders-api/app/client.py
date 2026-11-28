import httpx
from fastapi import HTTPException, status

from app.db import settings


class InventoryClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None) -> None:
        self.base_url = (base_url or settings.inventory_service_url).rstrip("/")
        self.timeout = timeout or settings.inventory_request_timeout

    async def reserve_stock(self, sku: str, quantity: int) -> dict:
        url = f"{self.base_url}/items/{sku}/reserve"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(url, json={"quantity": quantity})
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=f"Inventory service unreachable: {exc}",
            ) from exc

        if response.status_code == status.HTTP_200_OK:
            return response.json()

        if response.status_code in (status.HTTP_404_NOT_FOUND, status.HTTP_409_CONFLICT):
            detail = response.json().get("detail", "Inventory reservation failed")
            raise HTTPException(status_code=response.status_code, detail=detail)

        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Unexpected response from inventory service ({response.status_code})",
        )

    async def release_stock(self, sku: str, quantity: int) -> None:
        url = f"{self.base_url}/items/{sku}/release"
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                await client.post(url, json={"quantity": quantity})
        except httpx.RequestError:
            # Best-effort compensation when DB persistence fails
            pass
