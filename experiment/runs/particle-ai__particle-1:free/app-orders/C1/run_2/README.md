# Orders + Inventory microservices

Two FastAPI services backed by PostgreSQL:

- **inventory-api** — owns stock levels and reservations (`/inventory/...`).
- **orders-api** — owns orders, calls inventory-api over HTTP to reserve stock, then persists the order (`/orders/...`).

```
client ──► orders-api ──HTTP──► inventory-api
              │                     │
         orders-db             inventory-db
```

## Order flow

1. `POST /orders` generates an order UUID up front.
2. orders-api calls `POST /inventory/reservations` on inventory-api with that UUID as the
   idempotency key. inventory-api locks the SKU rows (`SELECT ... FOR UPDATE`), checks
   availability, and moves quantity from `available` to `reserved`.
3. If the reservation succeeds, orders-api persists the order with status `confirmed`.
4. If persistence fails, orders-api compensates by calling
   `DELETE /inventory/reservations/{order_id}` (best effort).
5. If inventory rejects (404 unknown SKU / 409 insufficient stock) orders-api returns 409;
   if inventory is unreachable it returns 503.

## Local run (docker compose)

```bash
docker compose up --build
```

Seed some stock:

```bash
curl -X PUT localhost:8001/inventory/SKU-1 \
  -H 'content-type: application/json' \
  -d '{"name":"Widget","quantity_available":100,"unit_price_cents":1999}'

curl -X PUT localhost:8001/inventory/SKU-2 \
  -H 'content-type: application/json' \
  -d '{"name":"Gadget","quantity_available":50,"unit_price_cents":4999}'
```

Place an order:

```bash
curl -X POST localhost:8000/orders \
  -H 'content-type: application/json' \
  -d '{"customer_id":"cust-1","items":[{"sku":"SKU-1","quantity":2,"unit_price_cents":1999}]}'
```

## Kubernetes

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/postgres-orders.yaml
kubectl apply -f k8s/postgres-inventory.yaml
kubectl apply -f k8s/inventory-api.yaml
kubectl apply -f k8s/orders-api.yaml
kubectl apply -f k8s/ingress.yaml
```

Replace the `image:` fields with your registry paths before applying.

## Notes / production hardening

- Schema is created with `Base.metadata.create_all` at startup for demo simplicity.
  In production use Alembic migrations run as a Kubernetes `Job` / init container.
- Secrets in the manifests are plaintext placeholders — use Sealed Secrets, External
  Secrets, or a cloud secret manager.
- The reservation call is idempotent on `order_id`, so retries are safe.
