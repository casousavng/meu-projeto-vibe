from fastapi import FastAPI
import requests
import os

app = FastAPI()
INVENTORY_URL = os.environ.get("INVENTORY_URL", "http://inventory-api:8001")


@app.get("/orders/{item_id}")
def create_order_preview(item_id: str):
    resp = requests.get(f"{INVENTORY_URL}/stock/{item_id}", timeout=5)
    return {"order_preview": True, "inventory": resp.json()}
