from fastapi import FastAPI
from .router import router as inventory_router

app = FastAPI(title="Inventory API")

app.include_router(inventory_router)
