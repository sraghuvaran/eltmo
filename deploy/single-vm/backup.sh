#!/usr/bin/env bash
# Back up the app database, the secret key and the data folder to a tarball.
#   sudo ./deploy/single-vm/backup.sh [/path/to/dir]   (default /var/backups/eltmo, or datakiln on a VM installed under that name)
set -euo pipefail
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
NS=eltmo; if kubectl get namespace datakiln >/dev/null 2>&1; then NS=datakiln; fi   # installed before the rename
OUT=${1:-/var/backups/$NS}; TS=$(date +%Y%m%d-%H%M%S); T=$(mktemp -d)
mkdir -p "$OUT"
kubectl -n $NS get secret -l app.kubernetes.io/instance=$NS -o yaml > "$T/secrets.yaml"
PG=$(kubectl -n $NS get pod -l app.kubernetes.io/component=postgresql -o name | head -1 || true)
if [ -n "$PG" ]; then
  kubectl -n $NS exec "$PG" -- sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$T/appdb.dump"
else echo "No bundled PostgreSQL: back up your external database separately." >&2; fi
APP=$(kubectl -n $NS get pod -l app.kubernetes.io/component=app -o name | head -1)
kubectl -n $NS exec "$APP" -- tar -C /data -cf - . > "$T/data.tar" || echo "warning: data folder not archived" >&2
tar -C "$T" -czf "$OUT/eltmo-$TS.tgz" . && chmod 600 "$OUT/eltmo-$TS.tgz"
rm -rf "$T"; echo "Wrote $OUT/eltmo-$TS.tgz (contains secrets: store it off the VM, encrypted)"
