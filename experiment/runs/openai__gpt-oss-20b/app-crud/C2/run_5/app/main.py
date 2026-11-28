from fastapi import FastAPI, Depends, HTTPException
from app.routers import products
from app.database import init_db, get_pool
import os

app = FastAPI(title="Product Service")

# Health check endpoint
@app.get("/health")
async def health():
    return {"status": "ok"}

# Include routers
app.include_router(products.router)

# Startup event to initialize DB connection pool
@app.on_event("startup")
async def startup():
    await init_db()

# Shutdown event to close DB pool
@app.on_event("shutdown")
async def shutdown():
    pool = get_pool()
    if pool:
        await pool.close()
