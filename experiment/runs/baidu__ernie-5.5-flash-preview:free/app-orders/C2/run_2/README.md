# Orders / Inventory — hardened FastAPI + PostgreSQL reference system

Two independently deployable services:

* `orders-api` — accepts orders, calls `inventory-api` over HTTP to reserve stock,
  then persists the order in PostgreSQL (database `orders`).
* `inventory-api` — owns stock and reservations (database `inventory`).

## Layout
