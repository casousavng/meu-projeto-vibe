# Orders and Inventory Microservices

This project contains two FastAPI services backed by PostgreSQL:

- `orders-api`: creates and retrieves orders.
- `inventory-api`: reserves inventory using row-level database locks.

The `orders-api` calls `inventory-api` over HTTP before persisting a confirmed order.

## Run locally with Docker Compose
