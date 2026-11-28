from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from starlette.responses import JSONResponse
import os

from .auth import router as auth_router
from .database import get_db_pool
from .auth import get_current_user
from .models import UserOut

app = FastAPI(title="Auth Service", version="1.0.0")

app.include_router(auth_router)

@app.get("/health", tags=["health"])
async def health():
    """Health check endpoint for Kubernetes."""
    return JSONResponse(content={"status": "ok"})

@app.get("/me", response_model=UserOut, tags=["user"])
async def read_me(current_user: dict = Depends(get_current_user)):
    """Return the current authenticated user."""
    return UserOut(id=current_user["id"], email=current_user["email"])
