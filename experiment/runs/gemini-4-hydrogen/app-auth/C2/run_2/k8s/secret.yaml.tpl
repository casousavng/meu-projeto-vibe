# Render with envsubst from CI/CD or secret manager before applying:
#   envsubst < k8s/secret.yaml.tpl | kubectl apply -f -
# Never commit populated credentials to version control.
apiVersion: v1
kind: Secret
metadata:
  name: auth-service-secrets
  namespace: auth-system
type: Opaque
stringData:
  DATABASE_URL: "${AUTH_DATABASE_URL}"
  REDIS_URL: "${AUTH_REDIS_URL}"
  JWT_SECRET_KEY: "${AUTH_JWT_SECRET_KEY}"
---
apiVersion: v1
kind: Secret
metadata:
  name: postgres-secrets
  namespace: auth-system
type: Opaque
stringData:
  POSTGRES_DB: "${POSTGRES_DB}"
  POSTGRES_USER: "${POSTGRES_USER}"
  POSTGRES_PASSWORD: "${POSTGRES_PASSWORD}"
---
apiVersion: v1
kind: Secret
metadata:
  name: redis-secrets
  namespace: auth-system
type: Opaque
stringData:
  REDIS_PASSWORD: "${REDIS_PASSWORD}"
