# Two-Service FastAPI + PostgreSQL System

Services:
- `orders-api`: accepts orders, reserves stock via `inventory-api`, persists orders in PostgreSQL.
- `inventory-api`: manages stock and reservations in PostgreSQL.

## Build images
