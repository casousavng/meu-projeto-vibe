from fastapi import FastAPI
from .router import router as orders_router

app = FastAPI(title="Orders API")

app.include_router(orders_router)
