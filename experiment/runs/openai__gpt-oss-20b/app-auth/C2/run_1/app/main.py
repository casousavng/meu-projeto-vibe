from fastapi import FastAPI
from app.routers import router as api_router
from app.health import router as health_router

app = FastAPI(title="Auth Service")

app.include_router(api_router, prefix="/api")
app.include_router(health_router)
