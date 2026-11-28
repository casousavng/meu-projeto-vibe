# Authentication Microservice

FastAPI authentication service backed by PostgreSQL and Redis.

## Endpoints

- `POST /register`
- `POST /login`
- `GET /me`

The login endpoint returns a JWT bearer token. Each issued token also creates a Redis session entry with the same expiration time. The `/me` endpoint requires both a valid JWT and an active Redis session.

## Local startup

Start PostgreSQL and Redis, then install dependencies:
