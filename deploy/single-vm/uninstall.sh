#!/usr/bin/env bash
# Remove Eltmo; with --all also remove k3s (and ALL data on it).
set -euo pipefail
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
NS=eltmo; if kubectl get namespace datakiln >/dev/null 2>&1; then NS=datakiln; fi   # installed before the rename
helm uninstall "$NS" -n "$NS" || true
[ "${1:-}" = --all ] && /usr/local/bin/k3s-uninstall.sh
echo "done (persistent volumes are kept unless --all: kubectl delete ns $NS to drop them)"
