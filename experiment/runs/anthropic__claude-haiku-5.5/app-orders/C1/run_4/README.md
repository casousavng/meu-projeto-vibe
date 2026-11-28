# Orders / Inventory sample system

Two FastAPI microservices backed by PostgreSQL:

- **inventory-api** owns stock levels and reservations (`items`, `reservations`).
- **orders-api** persists orders (`orders`, `order_items`) and calls inventory-api over HTTP to reserve stock for each line. If any line cannot be reserved, it releases the reservations it already made (compensation).

Reservation IDs are deterministic (`<order_id>:<sku>`), so retries are idempotent on both sides.

## Build images
