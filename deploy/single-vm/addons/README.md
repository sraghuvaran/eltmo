# Add-ons (extra stateful services)

Each `<name>.yaml` here is a set of Kubernetes manifests installed with the Eltmo release:

    sudo ./deploy/single-vm/install.sh --host H --addons "redis"

To add a service (a cache, a queue, a graph database if you ever need one), drop in a StatefulSet + Service (+ PVC) in the release's
namespace (`namespace: "{{ .Release.Namespace }}"`), then point Eltmo at it with `env:` in `values.local.yaml`
(for example `MY_SERVICE_URL: redis://redis:6379`). It scales later by raising `replicas`,
or by moving it to a managed service and changing only the URL. `redis.yaml` is an example.
