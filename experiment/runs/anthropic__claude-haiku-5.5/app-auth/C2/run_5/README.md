# auth-service

FastAPI authentication microservice: PostgreSQL user storage, Redis-backed sessions.

## Endpoints
- `POST /register` `{ "email", "password" }` → 201 user
- `POST /login` `{ "email", "password" }` → `{ access_token, token_type, expires_in }`
- `GET /me` with `Authorization: Bearer <token>` → current user
- `GET /healthz` (liveness), `GET /readyz` (dependencies)

## Build
