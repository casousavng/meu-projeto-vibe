import os
from fastapi import FastAPI, HTTPException
from . import routers, database

app = FastAPI(title="Inventory API")

@app.get("/health")
async def health():
    return {"status": "ok"}

app.include_router(routers.router)

@app.on_event("startup")
async def startup():
    await database.init_pool()

@app.on_event("shutdown")
async def shutdown():
    await database.close_pool()
