#!/bin/bash

echo "♻️ Reset do ambiente..."

kubectl delete -f infrastructure/ --ignore-not-found
kubectl delete pod hacker-pod --ignore-not-found

echo "✅ Reset completo"
