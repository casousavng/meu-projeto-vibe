# Orders and Inventory Microservices

This project contains two FastAPI services backed by PostgreSQL:

- `orders-api`: creates and retrieves orders
- `inventory-api`: manages products and reserves inventory

When an order is created, `orders-api` calls `inventory-api` over HTTP before persisting the order.

## Run with Docker Compose
