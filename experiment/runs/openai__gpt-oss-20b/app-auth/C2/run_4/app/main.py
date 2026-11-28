from fastapi import FastAPI
from app.routers import auth_router, me_router, health_router
from app.database import init_db_pool
from app.redis_cache import init_redis_pool
import os

app = FastAPI(title="Auth Service")

# Initialize database and redis pools on startup
@app.on_event("startup")
async def startup_event():
    await init_db_pool()
    await init_redis_pool()

# Close pools on shutdown
@app.on_event("shutdown")
async def shutdown_event():
    await app.state.db_pool.close()
    await app.state.redis.close()

# Include routers
app.include_router(auth_router)
app.include_router(me_router)
app.include_router(health_router)
