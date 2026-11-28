# Orders & Inventory FastAPI Microservices

## Secret Provisioning (No Hardcoded Credentials)

Create the `shop` namespace and provision `db-credentials` at deploy time using generated random credentials (or via an external secret manager such as External Secrets Operator / Sealed Secrets):
