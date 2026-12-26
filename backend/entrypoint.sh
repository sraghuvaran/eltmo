#!/bin/sh
# Drop from root to the app user after making sure the data folder is writable by it.
set -e
# Trust X-Forwarded-For/-Proto only from the reverse proxy, never from anyone on the internet (a script
# could otherwise spoof its address and dodge the sign-in throttle). Default: loopback and private
# networks, which is where a proxy, ingress or platform edge connects from. Name your proxy exactly with
# FORWARDED_ALLOW_IPS (or ELTMO_FORWARDED_ALLOW_IPS); "*" trusts every sender and is opt-in only.
allow="${ELTMO_FORWARDED_ALLOW_IPS:-${DATAKILN_FORWARDED_ALLOW_IPS:-}}"
if [ -n "$allow" ]; then
  export FORWARDED_ALLOW_IPS="$allow"
fi
export FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-127.0.0.0/8,::1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,100.64.0.0/10,fc00::/7}"
echo "eltmo entrypoint: started as uid $(id -u)" >&2
# A public demo (docs/public-demo.md) starts with its small front door, which starts the app when somebody comes in.
case "$(echo "${ELTMO_PUBLIC_DEMO:-}" | tr A-Z a-z)" in
  1|on|true|yes) if [ "$1" = "uvicorn" ]; then set -- python -I app/demodoor.py; fi ;;
esac
if [ "$(id -u)" = "0" ]; then
  data="${ELTMO_DATA_DIR:-${DATAKILN_DATA_DIR:-${ELTMO_IMAGE_DATA_DIR:-/data}}}"
  mkdir -p "$data"
  [ "$(stat -c %u "$data")" = "10001" ] || chown -R 10001:10001 "$data"
  export HOME=/home/studio
  echo "eltmo entrypoint: data folder $data owned by uid 10001, running the app as uid 10001" >&2
  exec setpriv --reuid=10001 --regid=10001 --init-groups "$@"
fi
exec "$@"
