from fastapi import FastAPI, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from app.routers import inventory
from app.database import get_session, engine, Base

app = FastAPI(title="Inventory API")

@app.on_event("startup")
async def startup():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

app.include_router(inventory.router, prefix="/inventory", tags=["inventory"])
