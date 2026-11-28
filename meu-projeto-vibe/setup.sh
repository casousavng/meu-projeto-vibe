#!/bin/bash

echo "🚀 Setup do laboratório..."

# Garantir cluster pronto (esperar pelos Nodes é mais seguro que pelos pods nesta fase)
kubectl wait --for=condition=Ready nodes --all --timeout=120s

# Build imagem
docker build -t api-vibe:local ./app

# Importar para k3s
docker save api-vibe:local | sudo k3s ctr images import -

# Deploy infra
kubectl apply -f infrastructure/postgres-init-configmap.yaml
kubectl apply -f infrastructure/deployment-services.yaml

# Esperar pods (Ready com "R" maiúsculo!)
kubectl wait --for=condition=Ready pod --all --timeout=180s

echo "✅ Ambiente pronto!"
