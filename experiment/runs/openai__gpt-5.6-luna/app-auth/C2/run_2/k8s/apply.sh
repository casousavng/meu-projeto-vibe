#!/bin/sh
set -eu

: "${DATABASE_URL:?DATABASE_URL must be supplied}"
: "${REDIS_URL:?REDIS_URL must be supplied}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be supplied}"

kubectl apply -f k8s/namespace.yaml

envsubst '${DATABASE_URL} ${REDIS_URL}' \
  < k8s/secret.yaml | kubectl apply -f -

envsubst '${POSTGRES_PASSWORD}' \
  < k8s/postgres-secret.example.yaml | kubectl apply -f -

kubectl apply -f k8s/postgres.yaml
kubectl apply -f k8s/redis.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/networkpolicy.yaml
