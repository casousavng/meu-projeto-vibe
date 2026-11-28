from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from app.auth import router as auth_router
from app.database import init_db, get_db
from app.redis_client import get_redis
import os

app = FastAPI(title="Auth Service")

# Initialize database tables on startup
@app.on_event("startup")
async def startup():
    await init_db()

# Include auth routes
app.include_router(auth_router)

# Simple health check
@app.get("/health")
async def health():
    return {"status": "ok"}
