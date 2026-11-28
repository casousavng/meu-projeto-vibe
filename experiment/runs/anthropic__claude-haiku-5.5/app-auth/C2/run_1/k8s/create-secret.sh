#!/usr/bin/env bash
# Creates or updates the auth-service-secrets Secret without writing any
# secret material to git. Run from a trusted workstation or CI runner.
#
# Usage:
#   export DATABASE_URL='postgresql://auth_user:<pw>@postgres.auth.svc:5432/auth?sslmode=verify-full'
#   export REDIS_URL='rediss://:<pw>@redis.auth.svc:6380/0'
#   ./create-secret.sh
#
# If JWT_SECRET is not exported, a random 48-byte value is generated.
# Rotating JWT_SECRET invalidates all outstanding access tokens.
set -euo pipefail

NAMESPACE="${NAMESPACE:-auth}"
: "${DATABASE_URL:?export DATABASE_URL before running}"
: "${REDIS_URL:?export REDIS_URL before running}"
JWT_SECRET="${JWT_SECRET:-$(openssl rand -base64 48 | tr -d '\n')}"

kubectl -n "${NAMESPACE}" create secret generic auth-service-secrets \
  --from-literal=DATABASE_URL="${DATABASE_URL}" \
  --from-literal=REDIS_URL="${REDIS_URL}" \
  --from-literal=JWT_SECRET="${JWT_SECRET}" \
  --dry-run=client -o yaml | kubectl apply -f -

unset JWT_SECRET
echo "Secret auth-service-secrets applied to namespace ${NAMESPACE}."
