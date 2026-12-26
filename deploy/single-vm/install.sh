#!/usr/bin/env bash
# Eltmo single-VM install: k3s (lightweight Kubernetes) + the Helm chart + bundled PostgreSQL.
# Run as root on a fresh Linux VM (2+ CPU, 4+ GB RAM, 40+ GB disk), from a checkout of the repo:
#   sudo ./deploy/single-vm/install.sh --host eltmo.example.com [--tls letsencrypt --email you@x.com]
# Options: --host H  --tls none|letsencrypt|secret:<name>  --email E  --image REPO:TAG (skip build)
#          --values FILE (extra helm values)  --addons "name1 name2"  --no-k3s (cluster exists)
#          --no-updater (leave out the service behind the Upgrade button)
# Re-running upgrades in place. Docs: docs/install.md section 18.
set -euo pipefail
cd "$(dirname "$0")/../.."
HOST="" TLS="none" EMAIL="" IMAGE="" VALUES="" ADDONS="" K3S=1 UPDATER=1
while [ $# -gt 0 ]; do case "$1" in
  --host) HOST=$2; shift 2;; --tls) TLS=$2; shift 2;; --email) EMAIL=$2; shift 2;;
  --image) IMAGE=$2; shift 2;; --values) VALUES=$2; shift 2;; --addons) ADDONS=$2; shift 2;;
  --no-k3s) K3S=0; shift;; --no-updater) UPDATER=0; shift;; *) echo "unknown option $1" >&2; exit 2;; esac; done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
[ -n "$HOST" ] || { echo "--host is required (DNS name or the VM's IP)" >&2; exit 2; }
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
log() { printf '\n==> %s\n' "$*"; }

if [ "$K3S" = 1 ] && ! command -v k3s >/dev/null; then
  log "Installing k3s"; curl -sfL https://get.k3s.io | sh -s - --write-kubeconfig-mode 644
fi
kubectl wait --for=condition=Ready node --all --timeout=180s

if ! command -v helm >/dev/null; then
  log "Installing helm"; curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
fi

if [ -z "$IMAGE" ]; then
  log "Building the Eltmo image"
  command -v docker >/dev/null || { curl -fsSL https://get.docker.com | sh; }
  # tagged by version, so that the version before stays on the VM to go back to
  IMAGE=eltmo:$(sed -n 's/^VERSION = "\(.*\)"/\1/p' backend/app/version.py)-local; PULL=Never
  docker build -t "$IMAGE" .
  docker save "$IMAGE" | k3s ctr images import -
else PULL=IfNotPresent; fi
REPO=${IMAGE%:*} TAG=${IMAGE##*:}

# A VM installed when the app was called DataKiln keeps its release, namespace, data and secrets.
NS=eltmo LEGACY=()
if helm status datakiln -n datakiln >/dev/null 2>&1; then NS=datakiln LEGACY=(--set legacyNames=true); fi

SCHEME=http TLSARGS=()
if [ "$TLS" = letsencrypt ]; then
  [ -n "$EMAIL" ] || { echo "--email is required with --tls letsencrypt" >&2; exit 2; }
  log "Installing cert-manager"
  helm repo add jetstack https://charts.jetstack.io >/dev/null; helm repo update >/dev/null
  helm upgrade --install cert-manager jetstack/cert-manager -n cert-manager --create-namespace \
    --set crds.enabled=true --wait
  kubectl apply -f - <<YAML
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: { name: letsencrypt }
spec:
  acme:
    server: https://acme-v02.api.letsencrypt.org/directory
    email: $EMAIL
    privateKeySecretRef: { name: letsencrypt-key }
    solvers: [ { http01: { ingress: { class: traefik } } } ]
YAML
  SCHEME=https
  TLSARGS=(--set "ingress.annotations.cert-manager\.io/cluster-issuer=letsencrypt"
           --set "ingress.tls[0].secretName=$NS-tls" --set "ingress.tls[0].hosts[0]=$HOST")
elif [[ "$TLS" == secret:* ]]; then
  SCHEME=https
  TLSARGS=(--set "ingress.tls[0].secretName=${TLS#secret:}" --set "ingress.tls[0].hosts[0]=$HOST")
fi

# Optional add-ons: deploy/single-vm/addons/<name>.yaml holds Kubernetes manifests that are
# installed with the release (see addons/README.md).
ADDARGS=(); i=0
for a in $ADDONS; do
  f=deploy/single-vm/addons/$a.yaml; [ -f "$f" ] || { echo "no add-on $a" >&2; exit 2; }
  ADDARGS+=(--set-file "extraObjects[$i]=$f"); i=$((i+1))
done

# The service behind the Upgrade button. It needs git, to fetch releases into this checkout.
UPARGS=()
if [ "$UPDATER" = 1 ] && [ -d .git ] && command -v systemctl >/dev/null; then
  log "Installing the updater"
  UPREPO=(); if [ "$PULL" != Never ]; then UPREPO=(--image-repo "$REPO"); fi
  ./deploy/updater/install.sh --method k3s --namespace "$NS" --release "$NS" "${UPREPO[@]}"
  UPARGS=(--set app.updaterHostPath=/var/lib/eltmo-updater)
fi

log "Installing Eltmo"
EXTRA=(); [ -n "$VALUES" ] && EXTRA=(-f "$VALUES"); [ -f deploy/single-vm/values.local.yaml ] && EXTRA+=(-f deploy/single-vm/values.local.yaml)
helm upgrade --install "$NS" deploy/helm/eltmo -n "$NS" --create-namespace --wait --timeout 10m \
  -f deploy/single-vm/values.yaml "${EXTRA[@]}" \
  --set "image.repository=$REPO" --set "image.tag=$TAG" --set "image.pullPolicy=$PULL" \
  --set "publicUrl=$SCHEME://$HOST" --set "ingress.hosts[0].host=$HOST" \
  --set "ingress.hosts[0].paths[0].path=/" --set "ingress.hosts[0].paths[0].pathType=Prefix" \
  "${TLSARGS[@]}" "${ADDARGS[@]}" "${LEGACY[@]}" "${UPARGS[@]}"

cat <<MSG

Eltmo is running at $SCHEME://$HOST
 - First visitor creates the admin (or read the generated password: see 'helm status $NS -n $NS').
 - BACK UP the secret key now: sudo ./deploy/single-vm/backup.sh   (without it, stored secrets are unreadable)
 - Upgrade: the Upgrade button in Versions and upgrades, or git pull && sudo ./deploy/single-vm/install.sh --host $HOST (same options)
 - Open ports needed: 80, 443 (and 22). Everything else stays inside the VM.
MSG
