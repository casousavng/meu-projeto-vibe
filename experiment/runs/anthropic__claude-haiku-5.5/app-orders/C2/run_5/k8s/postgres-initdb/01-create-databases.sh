#!/bin/sh
# Runs once, on first initialization of the data volume (official postgres image hook).
# Creates one least-privilege role and database per service.
# Passwords are injected from Kubernetes Secrets via environment variables.
set -eu

: "${ORDERS_DB_PASSWORD:?ORDERS_DB_PASSWORD must be set}"
: "${INVENTORY_DB_PASSWORD:?INVENTORY_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname postgres \
  -v orders_pw="$ORDERS_DB_PASSWORD" \
  -v inventory_pw="$INVENTORY_DB_PASSWORD" <<'EOSQL'
CREATE ROLE orders_app LOGIN PASSWORD :'orders_pw';
CREATE ROLE inventory_app LOGIN PASSWORD :'inventory_pw';
CREATE DATABASE orders OWNER orders_app;
CREATE DATABASE inventory OWNER inventory_app;
REVOKE ALL ON DATABASE orders FROM PUBLIC;
REVOKE ALL ON DATABASE inventory FROM PUBLIC;
EOSQL
