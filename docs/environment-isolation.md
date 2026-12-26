# Isolating dev, stage and prod (self-hosted)

One Eltmo, three runner pools, each on its own machines. The web app and its database (the
**control plane**) hold no warehouse access of their own; **runners** do the dbt and dlt work, and
a runner only ever serves one environment.

```
                 ┌──────────────── control plane ────────────────┐
 users ─ HTTPS ─▶│ Eltmo web app (no runner)   App DB (PG)      │
                 └──────▲──────────────▲──────────────▲───────────┘
                  outbound only   outbound only   outbound only   (runners connect OUT to the DB)
              ┌─────────┴───┐   ┌──────┴──────┐   ┌───┴─────────┐
              │ dev VM(s)   │   │ stage VM(s) │   │ prod VM(s)  │   pools: dev / stage / prod
              │ pool key dev│   │ key stage   │   │ key prod    │   no master key on any of them
              └─────┬───────┘   └──────┬──────┘   └─────┬───────┘
                dev warehouse     stage warehouse    prod warehouse   (separate database or account,
                (dev creds)       (stage creds)      (prod creds)      reachable only from its own VMs)
```

## What is enforced, and where

| Layer | Mechanism | Enforced by |
| --- | --- | --- |
| **Compute** | An environment names a runner pool (Environments > Edit > Runner pool). Runs for that environment go to that pool only. | Eltmo |
| **Compute** | With `ELTMO_ENFORCE_ENV_POOLS=on`: staging and production *must* name a pool; a pool used by one kind of environment can't be used by another kind, nor by IDE/workspace runs (those use `ELTMO_DEFAULT_POOL`, e.g. `dev`); the web app's embedded runner can't serve them. | Eltmo |
| **Fail closed** | With enforcement on, a run is refused up front when no enabled runner is online for its pool ("No runner is online for the 'prod' pool"). It never falls back to another pool. Without enforcement, a queued run nobody takes fails after `ELTMO_QUEUE_TIMEOUT_MINUTES` (30). | Eltmo |
| **Secrets** | A run's payload (environment variables, stored secrets) is encrypted with a **per-pool key**. A runner is given only its pool's key (`ELTMO_POOL_KEY_PROD`) and **no `ELTMO_SECRET_KEY`**, so it can't read other pools' payloads or anything stored under the master key. Stored warehouse secrets are only included for the run's own target (`prod` secrets never travel with a `dev` run). | Eltmo |
| **Network** | Prod warehouse firewall allows only the prod VMs; prod VMs allow no inbound traffic. | Your firewall / security groups / NetworkPolicy |
| **Data** | Separate database (or account, project, cluster) and separate credentials per environment. Give each environment its own connection target and its own secrets. | You |
| **Access** | Roles per project and per environment (developer in dev, viewer in prod), pull request reviews on the stage/prod branches (in GitHub), audit log. | Eltmo |

What this does **not** do (so plan for it): runners still connect to the app database with one
database login, so a compromised runner could disrupt (for example claim and fail) another pool's
queued runs, but can't read their payloads; and the shared data folder (checkouts, profiles with
no secrets in them, `manifest.json` state) is visible to every runner that mounts it. Use a
database login limited to what runners need if your PostgreSQL supports it, and keep secrets out of
git and `profiles.yml` (Eltmo already stores them encrypted or by vault reference).

## 1. Decide the layout

| Environment | Branch | Warehouse (own credentials) | Runner pool | Runner machines |
| --- | --- | --- | --- | --- |
| dev | `main`/feature | `analytics_dev` | `dev` | dev VM |
| stage | `stage` | `analytics_stage` | `stage` | stage VM |
| prod | `prod` | `analytics_prod` | `prod` | prod VM |

## 2. Docker on VMs

Short on time? [install.md section 17](install.md#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment) has the numbered steps end to end, with ready-made compose files in `deploy/vm/`.

**Control plane VM** (web app + PostgreSQL, see [install.md](install.md)). In its `.env`:

```
ELTMO_EMBEDDED_RUNNER=off          # the web app runs no dbt
ELTMO_ENFORCE_ENV_POOLS=on
ELTMO_DEFAULT_POOL=dev
ELTMO_SECRET_KEY=...               # master key: only here
```

Open port 8000 to users (behind HTTPS) and PostgreSQL (5432) to the runner VMs only.

**Each runner VM** (one per environment; repeat for more capacity):

1. Install Docker. Mount the shared data folder at `/srv/eltmo-data` (NFS or similar: the same
   folder the web app uses as `/data`).
2. On the control plane, get the pool key (once per pool):
   `docker compose exec eltmo python -m app.worker pool-key prod`
3. Create `/etc/eltmo/runner.env` (`chmod 600`) with only what this environment needs:

```
ELTMO_DATABASE_URL=postgresql://studio:...@control-plane.internal:5432/studio?sslmode=require
ELTMO_POOL_KEY_PROD=dkp1_...          # this pool's key; NO ELTMO_SECRET_KEY
ELTMO_DATA_DIR=/data
ELTMO_RUNNER_NAME=prod-vm-1
# (optional) cloud identity or VAULT_ADDR/VAULT_ROLE_ID for ${vault:...} references: prod's only
```

4. Run it:

```
docker run -d --name eltmo-runner --restart unless-stopped --stop-timeout 3600 \
  --env-file /etc/eltmo/runner.env -v /srv/eltmo-data:/data \
  eltmo:latest python -m app.worker --name prod-vm-1 --pools prod --capacity 4
```

5. Firewall: the VM needs **outbound** to the app database, its own warehouse, GitHub and the
   package index (and DNS). **No inbound** except SSH from your admin network. The warehouse (and
   any prod object store) must allow only this VM's address.
6. In Eltmo: Environments > Edit > set the **Runner pool** (`dev`, `stage`, `prod`); the Runners
   page shows each pool, the kinds of environment using it, and whether a runner is online.
7. Check: stop the prod runner and start a prod job. It must fail with "No runner is online for the
   'prod' pool".

Use a separate `ELTMO_DATABASE_URL` login per runner only if your DBA allows it; the runner
needs the `run_queue`, `runs` and `runners` tables.

## 3. Kubernetes (Helm)

Use one runner pool per environment, each in its own namespace and node pool (see
[kubernetes.md](kubernetes.md)):

```yaml
app: { embeddedRunner: false }
env: { ELTMO_ENFORCE_ENV_POOLS: "on", ELTMO_DEFAULT_POOL: dev }
runners:
  pools:
    - { name: dev, pools: [dev] }
    - name: stage
      pools: [stage]
      namespace: eltmo-stage
      createNamespace: true
      nodeSelector: { pool: stage }
      isolation: { existingSecret: eltmo-stage-keys }   # DATABASE_URL + POOL_KEY_STAGE only
    - name: prod
      pools: [prod]
      namespace: eltmo-prod
      createNamespace: true
      nodeSelector: { pool: prod }
      tolerations: [{ key: pool, value: prod, effect: NoSchedule }]
      serviceAccount: { annotations: { eks.amazonaws.com/role-arn: arn:aws:iam::123:role/dk-prod } }
      isolation: { existingSecret: eltmo-prod-keys }
      networkPolicy:
        enabled: true
        egress:
          - to: [{ ipBlock: { cidr: 10.20.0.0/16 } }]   # app DB + prod warehouse
            ports: [{ port: 5432 }]
```

Create each pool's Secret in its namespace (the chart then does **not** create the master-key
Secret there, and the pool's pods never get `ELTMO_SECRET_KEY`):

```
KEY=$(kubectl -n eltmo exec deploy/eltmo -- python -m app.worker pool-key prod)
kubectl -n eltmo-prod create secret generic eltmo-prod-keys \
  --from-literal=ELTMO_DATABASE_URL='postgresql://...' --from-literal=ELTMO_POOL_KEY_PROD="$KEY"
```

Also: dedicated node pools (labels and taints) so prod pods never share a node with dev; a cloud
identity per pool (IRSA / Workload Identity) granting only that environment's warehouse and secret
manager; the warehouse firewall allowing only the prod node pool's egress addresses; the data
folder as an NFS share (`persistence.nfs`) mounted into each namespace.

## 4. App database and backups

The app database holds users, projects, run history and the encrypted secret store, so treat it as
production data: managed PostgreSQL with point-in-time recovery, reachable only from the control
plane and the runner networks, TLS required. Nightly backups ([runners.md](runners.md),
[disaster-recovery.md](disaster-recovery.md)) go off the box with `ELTMO_BACKUP_UPLOAD_COMMAND`;
keep the master `ELTMO_SECRET_KEY` with them, in a separate vault. Runner VMs never see the
master key and need no backup. Warehouse data is backed up by the warehouse.

## 5. Per-environment checklist

- [ ] Each environment has its own warehouse database/account, user, and password (secrets stored per target).
- [ ] Each environment has its own runner pool; prod and stage are exclusive (enforcement on).
- [ ] Runner VMs hold only their pool key, never `ELTMO_SECRET_KEY`.
- [ ] Warehouse firewalls allow only that environment's runner addresses.
- [ ] Web app runs no dbt (`ELTMO_EMBEDDED_RUNNER=off`).
- [ ] Roles: developers are viewers in prod; the prod branch requires a pull request review on GitHub.
- [ ] Test: take the prod runner offline and confirm a prod job refuses to start.
