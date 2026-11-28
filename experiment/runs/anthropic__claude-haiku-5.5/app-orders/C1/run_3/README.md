# Orders + Inventory on FastAPI, PostgreSQL, and Kubernetes

Two FastAPI microservices:

- **inventory-api** owns stock levels (`items`) and stock reservations. Its database is `inventory`.
- **orders-api** owns orders and calls inventory-api over HTTP to reserve stock. Its database is `orders`.

Reservations are idempotent on `order_id`, so retries are safe. If orders-api cannot persist an order after reserving stock, it calls the release endpoint to compensate.

Layout:
