#!/usr/bin/env bash
# Install (or refresh) the updater: the service behind the Upgrade button in Versions and upgrades.
# Run as root on the server, from the checkout Eltmo was installed from:
#
#   Docker Compose:  sudo ./deploy/updater/install.sh
#   k3s:             done by deploy/single-vm/install.sh
#
# Options: --method compose|k3s     --image-repo REPO (pull releases from a registry instead of building)
#          --compose-file FILE      repeat for each file you start Eltmo with (default: docker-compose.yml, and
#                                   docker-compose.override.yml when there is one)
#          --project NAME           the Compose project name, when you use -p
#          --namespace N --release R (k3s)      --uninstall
# What it does and why it is a service of its own: docs/install.md, "The Upgrade button".
set -euo pipefail
cd "$(dirname "$0")/../.."
METHOD=compose REPO="" PROJECT="" NS=eltmo REL=eltmo FILES=() REMOVE=0
while [ $# -gt 0 ]; do case "$1" in
  --method) METHOD=$2; shift 2;; --image-repo) REPO=$2; shift 2;; --compose-file) FILES+=("$2"); shift 2;;
  --project) PROJECT=$2; shift 2;; --namespace) NS=$2; shift 2;; --release) REL=$2; shift 2;;
  --uninstall) REMOVE=1; shift;; *) echo "unknown option $1" >&2; exit 2;; esac; done
[ "$(id -u)" = 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
DIR=/var/lib/eltmo-updater LIB=/usr/local/lib/eltmo UNIT=/etc/systemd/system/eltmo-updater.service

if [ "$REMOVE" = 1 ]; then
  systemctl disable --now eltmo-updater 2>/dev/null || true
  rm -f "$UNIT" "$LIB/eltmo_updater.py" /etc/eltmo/updater.json "$DIR/outbox/status.json"
  systemctl daemon-reload
  echo "The updater is removed. Eltmo keeps running; upgrade it by hand (docs/install.md, section 13)."
  exit 0
fi

for tool in python3 git tar systemctl; do
  command -v $tool >/dev/null || { echo "$tool is needed" >&2; exit 1; }
done
[ -d .git ] || { echo "run this from a git checkout of Eltmo: releases are fetched with git" >&2; exit 1; }
if [ "$METHOD" = compose ]; then
  docker compose version >/dev/null || { echo "docker compose is needed" >&2; exit 1; }
  if [ ${#FILES[@]} = 0 ]; then
    FILES=(docker-compose.yml)
    if [ -f docker-compose.override.yml ]; then FILES+=(docker-compose.override.yml); fi
  fi
fi

install -d -m 755 "$DIR" "$DIR/outbox" "$LIB" /etc/eltmo
install -d -m 700 -o 10001 -g 10001 "$DIR/inbox"
install -m 755 deploy/updater/eltmo_updater.py "$LIB/eltmo_updater.py"
python3 - "$METHOD" "$PWD" "$REPO" "$PROJECT" "$NS" "$REL" "${FILES[@]}" <<'PY'
import json, os, sys
method, checkout, repo, project, ns, release, *files = sys.argv[1:]
path = "/etc/eltmo/updater.json"
try:
    cfg = json.load(open(path))          # keep what was tuned by hand
except (OSError, ValueError):
    cfg = {}
cfg.update(method=method, checkout=checkout, image_repo=repo, dir="/var/lib/eltmo-updater")
if method == "compose":
    cfg.update(compose_files=files, project=project)
else:
    cfg.update(namespace=ns, release=release)
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as fh:
    json.dump(cfg, fh, indent=2)
PY

cat > "$UNIT" <<UNIT
[Unit]
Description=Eltmo updater (installs a release when an admin presses Upgrade)
After=network-online.target docker.service k3s.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/env python3 $LIB/eltmo_updater.py serve
Restart=always
RestartSec=5
# an upgrade that is under way is finished or undone after a restart
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable eltmo-updater >/dev/null 2>&1

if [ "$METHOD" = compose ]; then
  if ! grep -qs '^ELTMO_UPDATER_HOST_DIR=' .env; then
    printf '\n# the service behind the Upgrade button (deploy/updater)\nELTMO_UPDATER_HOST_DIR=%s\n' "$DIR" >> .env
  fi
  echo "The updater is installed. Restart Eltmo once so that it sees it:  docker compose up -d"
fi
# during an upgrade the running service must not be interrupted by its own release's installer
if ! python3 -c "import json,sys; j=json.load(open('$DIR/outbox/status.json')).get('job'); sys.exit(0 if j and not j['finished_at'] else 1)" 2>/dev/null; then
  systemctl restart eltmo-updater
fi
