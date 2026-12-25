#!/usr/bin/env bash
# Deploys to a fresh three-node kind cluster and checks what the manifests promise.
# Needs Docker, kind, kubectl and Python. Remove it with: kind delete cluster --name task-api
set -euo pipefail
cd "$(dirname "$0")/.."

METRICS_SERVER=https://github.com/kubernetes-sigs/metrics-server/releases/download/v0.8.0/components.yaml
k() { kubectl --context kind-task-api --namespace task-api "$@"; }
smoke() { python3 -m scripts.smoke --url http://localhost:8080 "$@"; }
step() { printf '\n== %s\n' "$*"; }

if [ -n "${CI:-}" ]; then
  trap 'code=$?; if [ $code -ne 0 ]; then k get pods,hpa,events -o wide || true; k logs -l app=task-api --tail 40 || true; k logs mongodb-0 --tail 40 || true; fi; exit $code' EXIT
fi

step "Cluster and image"
kind create cluster --name task-api --config deploy/local/kind.yaml --wait 120s
docker build --tag task-api:local .
kind load docker-image task-api:local --name task-api
kubectl --context kind-task-api apply -f "$METRICS_SERVER"
kubectl --context kind-task-api -n kube-system patch deployment metrics-server --type json \
  -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'

step "Deploy"
[ -f deploy/local/task-api.env ] || python3 -m scripts.make_secrets
kubectl --context kind-task-api apply -k deploy/local
k rollout status statefulset/mongodb --timeout 180s
k rollout status deployment/task-api --timeout 180s
smoke

step "Data survives losing the database pod"
smoke --remember /tmp/task-id
k delete pod mongodb-0 --wait
k rollout status statefulset/mongodb --timeout 180s
smoke --recall /tmp/task-id

step "A rolling restart drops no requests"
k rollout status deployment/task-api --timeout 120s
smoke --steady 40 &
steady=$!
sleep 2
k rollout restart deployment/task-api
k rollout status deployment/task-api --timeout 180s
wait "$steady"

step "Only the API can reach the database"
address=$(k get pod mongodb-0 -o jsonpath='{.status.podIP}')
sed "s/replaced by the test/$address/" deploy/local/outsider.yaml | k apply -f -
k wait --for=jsonpath='{.status.phase}'=Succeeded pod/outsider --timeout 60s
k delete pod outsider --wait=false

step "The autoscaler can see CPU use"
for _ in $(seq 60); do
  used=$(k get hpa task-api -o jsonpath='{.status.currentMetrics[0].resource.current.averageUtilization}')
  [ -n "$used" ] && break
  sleep 3
done
[ -n "$used" ] || { echo "FAILED: no CPU metrics"; exit 1; }
echo "ok: CPU at ${used}% of the request"

printf '\nAll cluster checks passed.\n'
