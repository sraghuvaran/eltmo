# Running Eltmo on Kubernetes

There are two supported ways to run Eltmo:

| | Docker Compose | Kubernetes (Helm) |
| --- | --- | --- |
| Good for | one team, one machine, trying it out | several teams, production, a platform team that already runs Kubernetes |
| App | one container | several replicas behind a load balancer, rolling upgrades, health checks |
| Runs | inside the app container (plus an optional `runner` service) | runner pools per environment that scale with the run queue, optionally one pod per run |
| Isolation | none between runs | CPU and memory limits per run, prod runners in their own namespace |
| Effort | `docker compose up -d` | a cluster, a ReadWriteMany volume, a PostgreSQL database, KEDA for queue autoscaling |

If one machine is enough, keep Docker Compose ([deploy.md](deploy.md)). Everything below is
about the Helm chart in [`deploy/helm/eltmo`](../deploy/helm/eltmo).

## What the chart creates

```
                     Ingress
                        │
          ┌─────────────▼──────────────┐
          │  app Deployment (2+ pods)  │  web app + API, embedded runner for "default"
          │  leader lease in the DB:   │  the leader runs the scheduler, backups, clean-up
          └──────┬──────────────┬──────┘
                 │              │
     PostgreSQL (app DB)   /data (ReadWriteMany: checkouts, workspaces, profiles)
                 │              │
   ┌─────────────┴──────────────┴─────────────────────────────┐
   │ runner pool "prod" (namespace eltmo-prod)              │
   │  Deployment: python -m app.worker --pools prod            │
   │  KEDA ScaledObject: queued + running runs / capacity      │
   │  executor: kubernetes ─▶ one Job (pod) per run, with      │
   │                          its own CPU / memory limits      │
   └──────────────────────────────────────────────────────────┘
```

* **App replicas** (`app.replicas`, default 2) with startup, readiness and liveness probes on
  `/api/health`, a rolling update that never drops below the current count, a
  PodDisruptionBudget, and spread across nodes. The replicas elect a leader through a lease in
  the app database, so only one runs the job scheduler, nightly backup and lost-run clean-up
  (see [runners.md](runners.md)). Each pod's name is its instance name.
* **Runner pools** (`runners.pools`): one Deployment per pool, running
  `python -m app.worker --pools <pools>`. In the app, point an environment at the pool
  (**Environments > Edit > Runner pool**) and its jobs' runs go there.
* **Autoscaling on the run queue** with [KEDA](https://keda.sh): the `postgresql` scaler counts
  the pool's waiting and running runs in the app database, and KEDA keeps
  `ceil(runs / capacity)` runner pods, between `minReplicas` and `maxReplicas`. `minReplicas: 0`
  removes every runner pod while the pool is idle; the first queued run brings one back within
  `pollingInterval` seconds. Without KEDA, `autoscaling.type: hpa` scales on CPU instead.
* **Graceful scale-down**: a runner that gets SIGTERM (scale-down, upgrade, node drain) stops
  taking runs and waits for the ones it has, up to `drainSeconds` (default an hour), before it
  exits. Its pod's grace period is set to match, so scaling down never cuts a dbt run short.
* **One pod per run** (`executor: kubernetes`): the runner claims runs from the queue but starts
  a Kubernetes Job for each one, with `jobPod.resources` as its requests and limits, its own node
  selector and tolerations, and `activeDeadlineSeconds` as a time limit. The pod runs
  `python -m app.worker --run-one <run id>` and writes the log and result to the app database,
  so live logs, cancel and job retries work as usual. If the pod dies (OOMKilled, evicted, an
  image pull error), the run fails and its log says why. Two runs on the same checkout never run
  at once. The runner's service account gets a Role limited to Jobs and Pods in its own
  namespace; run pods get no Kubernetes API token.
* **Namespaces**: a pool can live in its own namespace (`namespace`, `createNamespace`), for
  example a locked-down `eltmo-prod` that alone may reach the production warehouse (add your
  own NetworkPolicies). The chart copies its Secret and ConfigMap into each namespace it uses.
* **The app database**: a bundled single PostgreSQL pod for trying it out
  (`postgresql.enabled`, default on), or your managed PostgreSQL (`database.url`).
* **Secrets**: `ELTMO_SECRET_KEY`, the database URL, the admin password and the metrics token
  live in a Secret the chart generates once and keeps across upgrades, or in your own
  (`existingSecret`, for example synced by External Secrets). Warehouse passwords stay in
  Eltmo's encrypted store, and `${vault:...}`, `${aws-sm:...}` and `${azure-kv:...}`
  references work as before ([secrets.md](secrets.md)): give the pods `VAULT_*` settings through
  `env` / `extraEnvFrom`, or a cloud identity through `serviceAccount.annotations` (each runner
  pool has its own, so prod runs can use a prod-only IAM role).

## Before you start

1. **An image your cluster can pull.** Build the repo's `Dockerfile` and push it:
   `docker build -t registry.example.com/eltmo:1.0 . && docker push registry.example.com/eltmo:1.0`.
2. **A ReadWriteMany storage class** for `/data` (EFS, Filestore, Azure Files, NFS, Longhorn RWX...).
   App replicas and runners share checkouts and workspaces there. For runner pools in other
   namespaces, either give `persistence.nfs` (the chart makes a PersistentVolume and claim on
   the same export in each namespace) or create a claim on the same share yourself and set the
   pool's `persistence.existingClaim`.
3. **PostgreSQL** for the app database (or the bundled one to start).
4. **KEDA** for queue autoscaling: `helm install keda kedacore/keda -n keda --create-namespace`.
   The KEDA postgresql scaler connects with `ELTMO_DATABASE_URL`; add `?sslmode=disable` to
   the URL if your database has no TLS (the bundled database already does).

## Install

A small production setup, `values-prod.yaml`:

```yaml
image: { repository: registry.example.com/eltmo, tag: "1.0" }
publicUrl: https://eltmo.example.com
ingress:
  enabled: true
  className: nginx
  hosts: [{ host: eltmo.example.com, paths: [{ path: /, pathType: Prefix }] }]
  tls: [{ hosts: [eltmo.example.com], secretName: eltmo-tls }]
postgresql: { enabled: false }
database: { url: "postgresql://eltmo:...@eltmo-db.internal:5432/eltmo?sslmode=require" }
persistence:
  storageClass: efs
  nfs: { server: fs-123.efs.us-east-1.amazonaws.com, path: / }   # only for pools in other namespaces
env:
  ELTMO_GITHUB_CLIENT_ID: Iv1.abc
extraEnvFrom:
  - secretRef: { name: eltmo-sso }   # ELTMO_GITHUB_CLIENT_SECRET, VAULT_TOKEN... in each namespace
runners:
  pools:
    - name: prod
      pools: [prod]
      namespace: eltmo-prod
      createNamespace: true
      executor: kubernetes
      autoscaling: { enabled: true, minReplicas: 1, maxReplicas: 3 }
      serviceAccount: { annotations: { eks.amazonaws.com/role-arn: arn:aws:iam::123:role/eltmo-prod } }
      jobPod:
        resources: { requests: { cpu: "2", memory: 4Gi }, limits: { cpu: "4", memory: 8Gi } }
    - name: stage
      pools: [stage]
      autoscaling: { enabled: true, minReplicas: 0, maxReplicas: 4 }
```

```bash
helm upgrade --install eltmo deploy/helm/eltmo -n eltmo --create-namespace -f values-prod.yaml
helm test eltmo -n eltmo        # checks /api/health and that the app uses PostgreSQL
```

The install notes print how to read the generated admin password. Back up the Secret's
`ELTMO_SECRET_KEY` together with the database: without it the secrets store can't be read.

### Every run in its own pod, including the default pool

App replicas run the `default` pool's runs (IDE builds, dev jobs) in their own process. To give
those runs pods of their own too, turn the embedded runner off and add a `default` pool:

```yaml
app: { embeddedRunner: false }
runners:
  pools:
    - name: default
      executor: kubernetes
      autoscaling: { enabled: true, minReplicas: 1, maxReplicas: 4 }
```

## Settings reference

All settings and their defaults are in [`values.yaml`](../deploy/helm/eltmo/values.yaml).
`runners.defaults` holds what every pool starts from; each entry of `runners.pools` overrides
any of it (`capacity`, `executor`, `resources`, `autoscaling`, `jobPod`, `namespace`,
`serviceAccount`, `persistence`, `env`, `extraEnv`, `extraEnvFrom`, `nodeSelector`,
`tolerations`, `affinity`).

The runner side of this is plain environment variables, also usable without the chart:

| Setting | Meaning |
| --- | --- |
| `ELTMO_RUNNER_EXECUTOR` / `--executor` | `local` (run dbt in the runner) or `kubernetes` (one Job per run) |
| `ELTMO_K8S_JOB_TEMPLATE` | the Job template file (JSON) for `kubernetes`, default `/etc/eltmo/job-template.json` |
| `ELTMO_K8S_NAMESPACE` | where run Jobs go, default the runner's own namespace |
| `ELTMO_DRAIN_SECONDS` | how long a stopping runner waits for its runs, default 3600 |

## Upgrades and operations

* `helm upgrade` rolls the app one pod at a time; a new pod takes traffic only once
  `/api/health` answers. Runner pods drain before they stop, so upgrades are safe during runs.
* **Admin > Runners and backups** lists every app pod and runner pod, what each runs and what
  waits in each pool. `/api/metrics` (bearer `ELTMO_METRICS_TOKEN`) exports
  `eltmo_queue_depth{pool}` and run metrics for Prometheus.
* Backups: the leader backs up the app database nightly into `/data/backups`; with a managed
  PostgreSQL, prefer its own snapshots and point-in-time recovery ([runners.md](runners.md)).

## Upgrading from DataKiln

The app and this chart were called DataKiln. Kubernetes can't rename a running release's volumes and selectors, so
a release from that time keeps its names. Add one line to your values and upgrade under the release's own name:

```yaml
legacyNames: true
```

```bash
helm upgrade datakiln deploy/helm/eltmo -n datakiln -f values-prod.yaml
```

The pods, volumes, labels and Secret keys (`DATAKILN_...`) stay the same, and so does your data. If you forget the line,
`helm upgrade` stops and says so. Tools that only render the chart, such as Argo CD, can't make that check, so set the value there
before you switch. `image.repository` now defaults to `eltmo`: set it if you relied on the old default.
