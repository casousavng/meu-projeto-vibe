# Auth Service

FastAPI microservice providing user registration, login and an authenticated
profile endpoint. Users live in PostgreSQL; sessions and refresh tokens live in
Redis, which makes logout and token revocation instantaneous.

## Endpoints

| Method | Path        | Auth | Description                                        |
|--------|-------------|------|----------------------------------------------------|
| POST   | `/register` | no   | Create an account (201). 409 if e-mail is taken.   |
| POST   | `/login`    | no   | Exchange credentials for an access/refresh pair.   |
| GET    | `/me`       | yes  | Return the authenticated user.                     |
| POST   | `/refresh`  | no   | Rotate the token pair (refresh tokens are single-use). |
| POST   | `/logout`   | yes  | Revoke the current session in Redis (204).         |
| GET    | `/healthz`  | no   | Liveness probe.                                    |
| GET    | `/readyz`   | no   | Readiness probe (checks PostgreSQL + Redis).       |

## Local run
