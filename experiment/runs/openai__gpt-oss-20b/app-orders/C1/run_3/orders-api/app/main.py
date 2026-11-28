from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from app.routers import orders
from app.database import get_session, engine, Base

app = FastAPI(title="Orders API")

# Create tables on startup
@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

app.include_router(orders.router, prefix="/orders", tags=["orders"])
