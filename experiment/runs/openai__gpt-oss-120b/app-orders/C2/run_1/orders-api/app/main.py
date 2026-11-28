import os
from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import JSONResponse
import httpx
import asyncpg
from . import schemas, database, routers

app = FastAPI(title="Orders API")

# Health check endpoint
@app.get("/health")
async def health():
    return {"status": "ok"}

# Include routers
app.include_router(routers.router)

# Startup / shutdown events for DB connection pool
@app.on_event("startup")
async def startup():
    await database.init_pool()

@app.on_event("shutdown")
async def shutdown():
    await database.close_pool()
