# Installing and deploying Eltmo

This is the one guide to installing Eltmo, from a laptop to a multi-team Kubernetes cluster.
It walks through each step in order and links to the reference pages for the details:
[deploy.md](deploy.md) (sign-in, roles, environments, jobs), [kubernetes.md](kubernetes.md)
(the Helm chart), [runners.md](runners.md) (runners, high availability, backups),
[secrets.md](secrets.md) (the secrets store and vaults) and [warehouses.md](warehouses.md).

**Contents**

1. [Pick a way to run it](#1-pick-a-way-to-run-it)
2. [Prerequisites](#2-prerequisites)
3. [Local quick start (one person)](#3-local-quick-start-one-person)
4. [Docker Compose (one team, one machine)](#4-docker-compose-one-team-one-machine)
5. [Kubernetes with the Helm chart](#5-kubernetes-with-the-helm-chart)
6. [The app database](#6-the-app-database)
7. [Sign-in, SSO and the first admin](#7-sign-in-sso-and-the-first-admin)
8. [GitHub: token and webhook](#8-github-token-and-webhook)
9. [Warehouse connections and secrets](#9-warehouse-connections-and-secrets)
10. [Environments: dev, stage and prod](#10-environments-dev-stage-and-prod)
11. [Runner pools and a locked-down prod runner](#11-runner-pools-and-a-locked-down-prod-runner)
12. [Backups and restore](#12-backups-and-restore)
13. [Upgrading and rolling back](#13-upgrading-and-rolling-back)
14. [Production checklist](#14-production-checklist)
15. [Troubleshooting](#15-troubleshooting)
16. [All settings](#16-all-settings)
17. [Three VMs quick start (control plane + a runner VM per environment)](#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment)
18. [One VM with Kubernetes (k3s) quick start](#18-one-vm-with-kubernetes-k3s-quick-start)

---

## 1. Pick a way to run it

| | Local | Docker Compose | Kubernetes (Helm) |
| --- | --- | --- | --- |
| For | one developer trying it out | one team on one machine | several teams, production |
| Sign-in | off (you are the admin) | on | on |
| App database | SQLite in `~/.eltmo` | PostgreSQL container | managed PostgreSQL (or a bundled pod to try it) |
| Where dbt runs | in the app process | in the app container, plus an optional `runner` container | app pods, plus runner pools per environment, optionally one pod per run |
| Scaling | none | a bigger machine | app replicas, runner pools autoscaled on the run queue |

**Which one?** For a small team, run **Docker Compose on one VM** ([section 4](#4-docker-compose-one-team-one-machine)): it is the simplest and the recommended default. Choose **one VM with Kubernetes (k3s)** ([section 18](#18-one-vm-with-kubernetes-k3s-quick-start)) if you expect to grow into more nodes or already run Kubernetes: same chart, one runner pool per environment, one pod per run. Use the full Helm chart ([section 5](#5-kubernetes-with-the-helm-chart)) on a cluster you already have.

> **Status:** neither the Compose-on-a-VM setup in sections 17 and 4 nor the k3s single-VM install (section 18) has been run on a real VM yet; expect small fixes on the first install.

All of them run the same code. You can start with Compose and move to Kubernetes later by pointing
the chart at the same PostgreSQL database and copying the `/data` volume and secret key.

### Sizing (estimates, not load-tested)

Eltmo has not been load-tested, so treat these as starting points. The heavy SQL runs in your
warehouse; the VMs mainly need memory for dbt parsing and dlt loads. "Large" means about 1,000+
models and 20 to 50 developers.

| Part | Size |
| --- | --- |
| App server | 8 vCPU, 32 GB RAM (each developer's dbt parse of a big project can use 1 to 2 GB at once) |
| Runner VM, one per environment | 4 to 8 vCPU, 16 to 32 GB RAM; give prod the larger size if dlt loads big tables (dlt buffers data in memory and on disk) |
| App database (PostgreSQL) | 2 to 4 vCPU, 8 GB RAM, ideally managed (RDS, Cloud SQL, Aiven) |
| Disk (data folder) | 200 to 500 GB SSD for workspaces, git checkouts, logs, dbt artifacts and dlt staging; more if you keep run history long |

One-VM setups (Docker Compose in [section 4](#4-docker-compose-one-team-one-machine) or single-VM
k3s in [section 18](#18-one-vm-with-kubernetes-k3s-quick-start); k3s itself adds roughly 1 GB):
- Small team (under 200 models, about 5 developers): 4 vCPU, 16 GB RAM.
- Mid-size team: 8 vCPU, 32 GB RAM.
- Larger than that: split runners onto their own VMs ([section 17](#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment))
  or a cluster ([section 5](#5-kubernetes-with-the-helm-chart)), using the app, runner and
  database sizes above.

## 2. Prerequisites

**Every install**

- A git repository with your dbt project (one repository; subfolders are fine). Eltmo supports
  single-repository projects; several dbt projects in the same repository work, multi-repo dbt Mesh
  does not.
- Network access from wherever dbt runs to your warehouse (PostgreSQL, DuckDB/MotherDuck,
  Redshift or BigQuery), and to `hub.getdbt.com` and any git hosts if your project uses
  `packages.yml`.

**Local**: Python 3.10 or newer, Node 20 or newer, git, and dbt with the adapters you use
(`dbt-core` plus `dbt-postgres`, `dbt-duckdb`, `dbt-redshift`, `dbt-bigquery`, `dbt-snowflake`, `dbt-databricks`).

**Docker Compose**: Docker with Compose v2, about 4 GB of memory for the app (more for big
projects or many runs at once) and disk for the data volume.

**Kubernetes**: Kubernetes, Helm 3, an image registry the cluster can pull from, a
**ReadWriteMany** storage class (EFS, Filestore, Azure Files, NFS, Longhorn RWX...), PostgreSQL
for the app database, an ingress controller with TLS, and optionally [KEDA](https://keda.sh) for
autoscaling runners on the queue.

**Optional**: a GitHub OAuth app or an OpenID Connect provider for sign-in, a GitHub token for
private repositories and pull requests, HashiCorp Vault / AWS Secrets Manager / Azure Key Vault
for warehouse secrets, an SMTP server, PagerDuty or Opsgenie for alerts, and an OpenTelemetry
collector or Prometheus for metrics.

## 3. Local quick start (one person)

```bash
git clone https://github.com/sraghuvaran/eltmo.git && cd eltmo
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt dbt-core dbt-postgres dbt-duckdb   # add dbt-redshift / dbt-bigquery / dbt-snowflake / dbt-databricks as needed

cd frontend && npm install && npm run build && cd ..
cd backend && uvicorn app.main:app --port 8000
```

Open <http://localhost:8000>. With no settings Eltmo runs in single-user mode: no sign-in,
you are the admin, the app database is SQLite and everything lives in `~/.eltmo` (or
`ELTMO_DATA_DIR`). To try it with data, register the 104-model demo:

```bash
python examples/retail_demo/scripts/simulate_history.py
```

For frontend development, run `npm run dev` in `frontend/`; it proxies `/api` to port 8000.

Turn sign-in on (`ELTMO_AUTH=on`) as soon as anyone else can reach the server: Eltmo
runs dbt and edits files on the machine it runs on.

## 4. Docker Compose (one team, one machine)

The image contains the web app, dbt Core, dlt and the PostgreSQL, DuckDB, Redshift, BigQuery,
Snowflake and Databricks adapters. `docker-compose.yml` starts Eltmo, a PostgreSQL database for the app (`appdb`),
and a demo PostgreSQL warehouse (`warehouse`, database `analytics`).

```bash
git clone https://github.com/sraghuvaran/eltmo.git && cd eltmo
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste into ELTMO_SECRET_KEY
$EDITOR .env        # set ELTMO_SECRET_KEY, APP_DB_PASSWORD, WAREHOUSE_PASSWORD, ELTMO_PUBLIC_URL
docker compose up -d --build
docker compose logs -f eltmo
```

Open `ELTMO_PUBLIC_URL` (default <http://localhost:8000>) and create the first admin. Unless that is a
localhost address, the page asks for the setup code from the log above.

Things to change before real use:

- **Your warehouse.** The `eltmo` service sets `PGHOST`, `PGUSER`, `PGPASSWORD` and
  `PGDATABASE` to the demo warehouse. Remove those lines (and the `warehouse` service) and add
  connections in the app instead ([section 9](#9-warehouse-connections-and-secrets)).
- **Passwords.** Change `APP_DB_PASSWORD` and `WAREHOUSE_PASSWORD` in `.env` *before* the first
  `up`: PostgreSQL only reads them when its volume is created.
- **HTTPS.** Put a reverse proxy (Caddy, nginx, a cloud load balancer) in front of port 8000 and
  set `ELTMO_PUBLIC_URL` to the `https://` URL, so cookies are marked secure and sign-in
  redirects work. The container already trusts `X-Forwarded-*` headers.
- **Smaller image.** Leave out adapters you don't use:
  `docker compose build --build-arg DBT_PACKAGES="dbt-core dbt-postgres"`.
- **A separate prod runner** on the same machine: `docker compose --profile runner up -d` starts
  a runner for the `prod` pool ([section 11](#11-runner-pools-and-a-locked-down-prod-runner)).

Data lives in three volumes: `studio-data` (`/data`: checkouts, workspaces, profiles,
`secret.key` if you didn't set one, backups), `appdb-data` and `warehouse-data`.

## 5. Kubernetes with the Helm chart

The chart is in [`deploy/helm/eltmo`](../deploy/helm/eltmo); [kubernetes.md](kubernetes.md)
explains everything it creates. The short version:

**1. Build and push the image.**

```bash
docker build -t registry.example.com/eltmo:1.0 .
docker push registry.example.com/eltmo:1.0
```

**2. Install KEDA** if you want runner pools to scale with the run queue:

```bash
helm repo add kedacore https://kedacore.github.io/charts
helm install keda kedacore/keda -n keda --create-namespace
```

**3. Write `values-prod.yaml`.** A production starting point, with a managed database, SSO and a
locked-down prod runner pool:

```yaml
image: { repository: registry.example.com/eltmo, tag: "1.0" }
publicUrl: https://eltmo.example.com
ingress:
  enabled: true
  className: nginx
  hosts: [{ host: eltmo.example.com, paths: [{ path: /, pathType: Prefix }] }]
  tls: [{ hosts: [eltmo.example.com], secretName: eltmo-tls }]

postgresql: { enabled: false }                      # use a managed database...
database: { url: "postgresql://eltmo:...@db.internal:5432/eltmo?sslmode=require" }

persistence:
  storageClass: efs                                 # must be ReadWriteMany
  nfs: { server: fs-123.efs.us-east-1.amazonaws.com, path: / }   # only for pools in other namespaces

env:
  ELTMO_OIDC_ISSUER: https://accounts.google.com
  ELTMO_OIDC_CLIENT_ID: 1234.apps.googleusercontent.com
  ELTMO_OIDC_NAME: Google
  ELTMO_OIDC_ALLOWED_DOMAINS: example.com
  ELTMO_ADMIN_EMAILS: lead@example.com
  ELTMO_ALLOW_SIGNUP: "false"
extraEnvFrom:
  - secretRef: { name: eltmo-sso }               # ELTMO_OIDC_CLIENT_SECRET, VAULT_TOKEN...

runners:
  pools:
    - name: prod
      pools: [prod]
      namespace: eltmo-prod
      createNamespace: true
      executor: kubernetes                          # one pod per run
      autoscaling: { enabled: true, minReplicas: 1, maxReplicas: 3 }
      serviceAccount: { annotations: { eks.amazonaws.com/role-arn: arn:aws:iam::123:role/eltmo-prod } }
      jobPod:
        resources: { requests: { cpu: "2", memory: 4Gi }, limits: { cpu: "4", memory: 8Gi } }
    - name: stage
      pools: [stage]
      autoscaling: { enabled: true, minReplicas: 0, maxReplicas: 4 }
```

Create the `eltmo-sso` Secret in the release namespace **and** in every runner namespace
(here `eltmo-prod`), because `extraEnvFrom` is used by every pod.

**4. Install and test.**

```bash
helm upgrade --install eltmo deploy/helm/eltmo -n eltmo --create-namespace -f values-prod.yaml
helm test eltmo -n eltmo     # checks /api/health and that the app uses PostgreSQL
```

The install notes print the URL, how to read the generated admin password, and which runner
pools exist. Without an ingress, try it with
`kubectl -n eltmo port-forward svc/eltmo 8000:80`.

**5. Keep the secret key.** The chart generates `ELTMO_SECRET_KEY` once and keeps it across
upgrades in its Secret. Copy it somewhere safe now (or bring your own Secret with
`existingSecret`, for example from External Secrets). Without it, the encrypted secrets in the
app database can't be read.

## 6. The app database

Eltmo keeps users, projects, connections, jobs, run history, the run queue and the audit log
in its own database (not your warehouse).

| | When | Setting |
| --- | --- | --- |
| SQLite | local, single user | nothing: `<data dir>/studio.db` |
| PostgreSQL | any shared install; required for several app servers or separate runners | `ELTMO_DATABASE_URL=postgresql://user:pass@host:5432/eltmo` |

For PostgreSQL, create an empty database and a user that owns it; Eltmo creates and updates
its tables itself at start-up (there is no separate migration step). Use `?sslmode=require` for
managed databases. With Helm, the KEDA scaler connects with the same URL, so add
`?sslmode=disable` if your database has no TLS.

Docker Compose and the Helm chart's bundled `postgresql` pod are fine to start with. For
production use a managed PostgreSQL (RDS, Cloud SQL, Azure Database) with its own snapshots and
point-in-time recovery.

## 7. Sign-in, SSO and the first admin

Sign-in is on when `ELTMO_AUTH=on` (the default in the Docker image and the chart).

**The first admin.** Open Eltmo and create it in the browser. On any address other than localhost the page
asks for a **setup code**, which Eltmo prints in its log while it has no users (`docker compose logs eltmo`,
`kubectl -n eltmo logs deploy/eltmo`), so a stranger who finds the server first gets nowhere. To create the
admin without a browser, set `ELTMO_ADMIN_USER` and `ELTMO_ADMIN_PASSWORD`: the account is made at start-up if
it doesn't exist (the Helm chart does this). In single-user mode an admin turns sign-in on under **Settings**.

**SSO with OpenID Connect** (Google Workspace, Okta, Microsoft Entra ID, Keycloak, Auth0...). Under
**Admin → Sign-in**:

1. Copy the redirect address shown there, and register a web application with it at your provider.
2. Enter the issuer address (`https://accounts.google.com`, `https://<tenant>.okta.com`,
   `https://login.microsoftonline.com/<tenant-id>/v2.0`), the client ID and the client secret. **Check address**
   asks the provider whether the issuer is right. Save.
3. Press **Test sign-in**. You go to the provider and back, and see who signed in, with which groups and as
   what. The test signs nobody in and creates no account.

**GitHub sign-in.** On the same page, with an OAuth app you create at
<https://github.com/settings/developers> (or under your organization's settings). Name your organization to let
in only its members. People who sign in with GitHub push and open pull requests as themselves.

**Who gets in, and as what** is on that page too: the role of new people (viewer unless you change it), whether
new people get an account at all, the emails that always become admins, and how long a sign-in lasts. By default
GitHub sign-in without an organization creates no new accounts.

**Password sign-in off.** Once SSO works you can turn passwords off. Eltmo only accepts that after a test (or
real) sign-in as an admin worked with exactly the settings in force, and then refuses changes to the provider
that would leave no way in. If the provider itself breaks later, set `ELTMO_IGNORE_SAVED_SETTINGS=true` and
restart: the password form is back, with the settings of the server instead of the saved ones. Without an admin
password, also set `ELTMO_ADMIN_USER` (a new name) and `ELTMO_ADMIN_PASSWORD`. Correct the settings, then remove
the variables.

**Map SSO groups to roles and teams.** Instead of setting roles by hand, let your identity
provider decide. In **Admin → Sign-in**, under Groups, name the groups that are admins, developers and
viewers, and which group goes with which team; the mapping is applied at every sign-in (highest
role wins, people leave mapped teams when they leave the group, and you can refuse sign-in for
people in none of the groups). The provider must send a group claim: `groups` (Okta, Auth0 with
a rule, Entra ID with group claims enabled, Keycloak with a groups mapper), or a nested one such
as `realm_access.roles`. With GitHub sign-in, groups are organization teams written
`org/team-slug`. A role an admin sets by hand on the Users page is *pinned*: the groups then only
manage that person's teams. To configure it as code, set `ELTMO_OIDC_GROUPS_CLAIM` and
`ELTMO_OIDC_ADMIN_GROUPS` / `_DEVELOPER_GROUPS` / `_VIEWER_GROUPS` (comma separated). The first
admin and `ELTMO_ADMIN_EMAILS` stay admins whatever their groups say, and the last admin is never
demoted by a group change.

**API tokens and service accounts.** Anyone can create tokens on their **Account** page, capped
at a lower role and limited to some projects, and rotate them. For Airflow, CI and scripts, an
admin creates a **service account** (Admin → API tokens): it cannot sign in, and its tokens are
listed, rotated and revoked in one place. `ELTMO_TOKEN_MAX_DAYS` stops tokens from living
forever. The audit log records which token made each change.

**Limits.** **Admin → Usage and limits** sets API rate limits per person and per token, and per
project: runs at once, runs per day (and per person), the longest a run may take, and a monthly
warehouse budget that warns, or blocks runs by people and pull request checks (scheduled jobs
keep running unless you say otherwise). See `docs/disaster-recovery.md` for backups.

After the first sign-in, admins create **teams** on the Users page and give people or teams
roles per project and per environment (for example developer in Development, viewer in
Production) on each project's **Access** page. See [deploy.md](deploy.md#roles).

## 8. GitHub: token and webhook

**The service account token** lets jobs clone and pull private repositories over HTTPS and lets
Eltmo open pull requests and post CI results. An admin saves it under
**Settings → Service account for jobs**. Use a fine-grained personal access token (or a machine
user's token) for the repositories you register, with **Contents: read and write** and
**Pull requests: read and write**; add **Commit statuses: read and write** for pull request CI.
It is stored encrypted with `ELTMO_SECRET_KEY`. Developers who sign in with GitHub, or connect
GitHub on their **Account** page, use their own identity for their commits and pull requests.

Then add the project: **Projects → Add a project**, paste the repository's HTTPS URL, pick the
branch and, if the dbt project is in a subfolder, the folder. A folder already on the server
also works (with Kubernetes it must be on the shared `/data` volume).

**The webhook** (for pull request CI). Under **Pull request CI → Settings**:

1. Pick the environment to compare against (Production by default; it must have run a job once)
   and the connection CI builds with (it must be able to read production's tables).
2. Click **Make a secret** and copy it with the payload URL shown,
   `<ELTMO_PUBLIC_URL>/api/github/webhook`.
3. On GitHub: repository **Settings → Webhooks → Add webhook**, content type
   `application/json`, paste the secret, and choose **Pull requests** under "Let me select
   individual events".

GitHub must be able to reach `ELTMO_PUBLIC_URL` for the webhook. Details:
[deploy.md](deploy.md#pull-request-ci-slim-ci).

## 9. Warehouse connections and secrets

Admins (or project admins) add targets on **Connections**: PostgreSQL, DuckDB/MotherDuck,
Redshift (password or IAM) and BigQuery (OAuth or service account). Each connection is a dbt
target in a `profiles.yml` that Eltmo manages; **Test** checks it. See
[warehouses.md](warehouses.md).

**Secrets never go into `profiles.yml`.** A password, token or key typed on the Connections page
is encrypted in the app database, and the file only names an environment variable that Eltmo
sets when it runs dbt. If an existing `profiles.yml` already holds plain-text passwords,
**Secure secrets** moves them all into the store.

**Or keep secrets in your vault** and type a reference instead of the value:

| Reference | Source | What the server needs |
| --- | --- | --- |
| `${vault:secret/data/dbt/prod#password}` | HashiCorp Vault (KV 1 or 2) | `VAULT_ADDR` and `VAULT_TOKEN`, or AppRole (`VAULT_ROLE_ID`, `VAULT_SECRET_ID`); `VAULT_NAMESPACE` for Enterprise/HCP |
| `${aws-sm:prod/warehouse#password}` | AWS Secrets Manager | `pip install boto3` (not in the image) and AWS credentials: an instance or pod role, `AWS_PROFILE`... |
| `${azure-kv:my-vault/warehouse-password}` | Azure Key Vault | `pip install azure-identity azure-keyvault-secrets` (not in the image) and a managed identity or `AZURE_*` credentials |

References are checked when saved and cached for five minutes, so rotating a secret in the vault
needs no change in Eltmo. Whatever runs dbt reads them: give the same vault settings or cloud
identity to separate runners, and on Kubernetes give each runner pool its own
`serviceAccount.annotations` so only the prod pool can read prod secrets. For AWS or Azure,
build the image with the extra packages, for example by adding them to `DBT_PACKAGES`:
`--build-arg DBT_PACKAGES="dbt-core dbt-postgres boto3"`. Details: [secrets.md](secrets.md).

## 10. Environments: dev, stage and prod

Each environment is a git branch plus its own database connection, so the three never share a
branch or a database. Set them up per project on **Environments**:

| Environment | Kind | Branch | Connection (dbt target) | Runner pool |
| --- | --- | --- | --- | --- |
| Development | development | each developer's own | `dev` (each developer can use their own user and schema) | `default` |
| Staging | staging | `stage` | `stage`, its own database | `stage` (optional) |
| Production | production | `main` | `prod`, its own database | `prod` |

1. **Create the branches** in git (`stage`, and `main` for production).
2. **Create one connection per database** on Connections: `dev`, `stage`, `prod`. Use vault
   references or the encrypted store for their passwords.
3. **Create the environments** and pick each one's kind, branch, connection, threads, dbt vars,
   environment variables and secret variables. Leave the runner pool empty to use `default`, or
   name a pool ([section 11](#11-runner-pools-and-a-locked-down-prod-runner)).
4. **Developers' own credentials.** On Environments, each developer can save their own
   warehouse user, password and schema for Development (for example `dbt_<username>`).
5. **Reviews.** Protect the `prod` branch on GitHub so a pull request into it needs an approving
   review. Job runs themselves need no sign-off in Eltmo.
6. **Jobs.** Create jobs and assign each to Staging or Production. A job pulls its environment's
   branch, builds with its connection and saves the manifest for the environment picker and
   for comparing changes. Run each Production job once so CI has state to compare with.

Staging and production each get their own checkout under
`<data dir>/environments/<project>/<environment>`; developers each get a workspace under
`<data dir>/workspaces/<project>/<username>`.

**Where developers get their raw data.** Eltmo has no "defer to production": developers
rebuild the models they select in Development (each in a schema of their own once they set one under
Your development credentials). The recommended setup is that each
environment loads its own raw data (dlt ingestion runs in Development, Staging and Production),
so every database is self-contained; Development can load a sample. On BigQuery, Redshift and
Snowflake you can instead point dev sources at the production database, and on DuckDB use
`attach`. **PostgreSQL can't query across databases**, so on Postgres use the recommended setup
(or keep source tables in another schema of the dev database).

## 11. Runner pools and a locked-down prod runner

Every run goes through a queue in the app database. The app servers run the `default` pool
themselves. An environment that names another pool (for example `prod`) waits for a runner that
serves that pool. A runner only connects *out* (to the app database, the warehouse, git and the
vault), so it can sit in a production network that the web app can't reach.

A runner needs:

- the same `ELTMO_DATABASE_URL` (PostgreSQL) and `ELTMO_SECRET_KEY` as the app;
- the same data folder (`ELTMO_DATA_DIR`) as a shared volume;
- dbt with the adapters, and network access to its warehouse and the vault.

**Docker Compose**: `docker compose --profile runner up -d` starts the `runner` service for the
`prod` pool, on the same machine and volume. To run it on another machine, use the same image
there with the variables above and a shared folder (NFS) mounted at `/data`.

**On separate VMs, one per environment**: follow the numbered steps in [section 17](#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment).

**Without Docker**:

```bash
ELTMO_DATABASE_URL=postgresql://... ELTMO_SECRET_KEY=... ELTMO_DATA_DIR=/data \
python -m app.worker --name prod-runner-1 --pools prod --capacity 4
```

**Kubernetes**: add a pool under `runners.pools` (see the `prod` pool in
[section 5](#5-kubernetes-with-the-helm-chart)). For a locked-down prod pool:

- give it its own namespace (`namespace: eltmo-prod`, `createNamespace: true`) and add
  NetworkPolicies so only that namespace can reach the production warehouse;
- give it a prod-only cloud identity with `serviceAccount.annotations`;
- use `executor: kubernetes` so every run gets its own pod with `jobPod.resources` limits and no
  Kubernetes API token;
- mount the shared data folder in that namespace through `persistence.nfs`, or your own claim
  in `persistence.existingClaim`.

Then in the app: **Environments → Production → Edit → Runner pool = `prod`**.
**Admin → Runners and backups** shows every server and runner, how busy each is, and what is
waiting in each pool. A runner that stops (SIGTERM) finishes its runs first, for up to
`ELTMO_DRAIN_SECONDS` (default an hour). More in [runners.md](runners.md).

## 12. Backups and restore

**What to back up**

| What | Why | How |
| --- | --- | --- |
| The app database | users, projects, jobs, history, audit log, encrypted secrets | Eltmo's nightly backup, or your managed database's snapshots |
| `ELTMO_SECRET_KEY` (or `/data/secret.key`) | decrypts every stored secret | store it in your secret manager, apart from the backups |
| The `/data` volume | checkouts and workspaces | optional: everything can be re-cloned except developers' uncommitted work |

The warehouse and the git repositories are not part of Eltmo's backups.

**Built-in backups.** The leader server backs up the app database every night at 03:00 UTC
(`ELTMO_BACKUP_SCHEDULE`, a cron expression, or `off`) into `<data dir>/backups`
(`ELTMO_BACKUP_DIR`), keeping the newest 14 (`ELTMO_BACKUP_KEEP`). SQLite is copied
while running; PostgreSQL uses `pg_dump --format=custom` (the Docker image includes the
PostgreSQL client tools). Take one now from **Admin → Runners and backups**, or:

```bash
docker compose exec eltmo python -m app.backup create            # Docker Compose
kubectl -n eltmo exec deploy/eltmo -- python -m app.backup create   # Kubernetes
```

Each backup is checked right after it is taken, and the page warns when backups are stale or
fail their check. Copy backups off the server by setting `ELTMO_BACKUP_UPLOAD_COMMAND`, for
example `aws s3 cp {file} s3://my-bucket/eltmo/{name}`. The full runbook, the scenarios (lost
database, lost region, lost secret key) and how to rehearse a restore are in
[disaster-recovery.md](disaster-recovery.md).

**Restore**

1. Stop every app server and runner (`docker compose stop eltmo runner`, or scale the app and
   runner Deployments to 0).
2. `python -m app.backup list` (it reads the files on disk), pick a backup or use `latest`, and
   check it with `python -m app.backup verify <file>`.
3. `python -m app.backup restore <file>` (SQLite keeps the current database as
   `studio.db.before-restore`; PostgreSQL runs `pg_restore --clean`). With everything stopped,
   run it in a one-off container, e.g. `docker compose run --rm eltmo python -m app.backup restore <file>`.
4. Make sure the same secret key is in place.
5. Start the app servers, then the runners. Runs that were in progress are marked failed.

## 13. Upgrading and rolling back

Releases are numbered `v<major>.<minor>.<patch>`, tagged in git, and listed in
[CHANGELOG.md](../CHANGELOG.md) with flags: **needs-migration** (the app database changes at first
start) and **breaking** (read the notes before upgrading). Admin > Versions and upgrades shows the
running version, the latest release, the notes and the state of the database schema.
Pin images and the Helm chart to a version (`image.tag=0.5.0`), not `latest`.

**What an upgrade does.** The app database has numbered migrations (a `schema_version` table).
When the new version starts and finds pending ones on a database that is not new, it first takes a
backup, proves that it can be restored, and only then migrates. SQLite backups are opened and read back;
PostgreSQL backups are restored into a temporary database on the same server, or only read through
when the database user may not create databases. If the backup
cannot be taken or fails its check, nothing is changed and the app does not start (the log says
why). Several replicas can start together: one migrates, the others wait for it. Runners never
migrate; they wait until the web app has. Your data, workspaces, settings and each environment's
pinned dbt versions carry over. PostgreSQL needs `pg_dump` on the app server (the image has it);
if your database service snapshots for you, `ELTMO_UPGRADE_BACKUP=off` skips this backup.
The newest five are kept (`ELTMO_UPGRADE_BACKUP_KEEP`), named `*-preupgrade-s<from>-to-s<to>*`,
and also copied off the server when `ELTMO_BACKUP_UPLOAD_COMMAND` is set.

### The Upgrade button

On one server (Docker Compose, or the k3s install of [section 18](#18-one-vm-with-kubernetes-k3s-quick-start))
an admin upgrades in **Admin > Versions and upgrades**: read what changes, press **Upgrade**, confirm. Everything else happens
by itself:

| Step | What happens | Who notices |
| --- | --- | --- |
| Get the new version ready | the release is fetched and its image built or pulled | nobody |
| Wait for running jobs | running jobs, and jobs that follow from them, finish (2 hours at most); new runs are held back. **Cancel** works until here | new runs wait |
| Back up everything | the database and every file in the data folder: checkouts, uncommitted edits, DuckDB files, the secret key. Both are checked | everybody can look, nobody can change anything |
| Start the new version | the containers are replaced and the database is updated | Eltmo is away for a moment |
| Check that it works | it must answer, be the right version and stay up | |
| Open Eltmo again | | back to normal |

**If the new version does not work, the old one comes back by itself**, and if it cannot run on the changed database, the
backup from a minute earlier is restored first. Nobody can change anything between the backup and the end, so nothing is lost.
Everyone who has Eltmo open sees a notice. Unsaved text in an editor stays in the browser: keep the page open and save when
the notice is gone. Scheduled jobs that came due during the upgrade start right after it.

**Setting it up.** The k3s installer sets it up. With Docker Compose, once, on the server, in the git checkout Eltmo runs from:

```bash
sudo ./deploy/updater/install.sh       # add --image-repo ghcr.io/you/eltmo to pull releases instead of building them
docker compose up -d
```

The server needs Python 3.8 or newer, systemd, about 6 GB of free disk, and git access to the repository: the updater runs git as the owner of
the checkout, so what works for that person (a deploy key, a saved token) works for it. It offers version tags (`v0.5.0`) only.
Keep your own changes in `docker-compose.override.yml`, `.env` or `values.local.yaml`; the updater stops when a file you
edited is also changed by the release.

**Why a separate service.** A web app that can replace its own containers can take over the server, and so can anyone who breaks into it.
Eltmo has no such rights. It leaves a request in a folder (`/var/lib/eltmo-updater/inbox`), and the updater, a small program that runs
as root, decides by itself: it only installs the newest release of the repository in its own settings (`/etc/eltmo/updater.json`), never an
older one. Whoever can push tags to that repository decides what your servers run, so protect the tags.

**When you still upgrade by hand:** runner servers of their own ([section 17](#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment); the page lists those that are behind),
Kubernetes clusters other than the k3s install, and hosting platforms such as Railway.

**If an upgrade goes wrong.** The page says what happened. On the server: `journalctl -u eltmo-updater`, and the full output of every
command in `/var/lib/eltmo-updater/logs`. A server that restarts in the middle finishes or undoes the upgrade when it is back. If the page says
**Needs attention**, going back failed too; both backups are in the data folder's `backups`, named `*-preupgrade-v<from>-to-v<to>*`:

1. Stop the app and the runners. With Compose: `docker compose stop eltmo runner`.
2. Start from the old release: `git checkout v<from>`, `docker tag eltmo:before-upgrade eltmo:latest`.
3. `docker compose run --rm eltmo python -m app.backup restore <the .pgdump file>`. Only if files are damaged, also the `eltmo-data-*.tar.gz`;
   it moves the current files aside, into `replaced.before-restore-<time>`.
4. `docker compose up -d --no-build`, then `docker compose exec eltmo python -m app.upgrading resume`.

The two newest file backups and five newest database backups are kept. `sudo ./deploy/updater/install.sh --uninstall` removes the updater.

**Upgrade by hand**

1. Read the CHANGELOG sections between your version and the new one. Take a backup you trust
   ([section 12](#12-backups-and-restore)) if you do not rely on the automatic one.
2. **Docker Compose**: `git fetch --tags && git checkout v0.5.0 && docker compose up -d --build`. The app
   restarts; runs in progress in the app container are marked failed (jobs with retries retry them).
   A separate `runner` waits for its runs before stopping (`stop_grace_period: 1h`).
3. **Kubernetes / single VM**: `helm upgrade eltmo deploy/helm/eltmo -n eltmo -f values-prod.yaml --set image.tag=0.5.0`
   (the chart's `appVersion` is the default tag). App pods roll one at a time; runner pods
   finish their runs before they stop.
4. **Local**: `git checkout v0.5.0`, `pip install -r backend/requirements.txt`, rebuild the frontend, restart.
5. Open Versions and upgrades: the version, schema and runner versions should all match.

**Upgrading from DataKiln, the app's earlier name**

Your settings, data, secrets and repositories keep working under their old names. Only the install files changed:

* **Docker Compose**: nothing to change. `.env` works with `DATAKILN_` or `ELTMO_` names; when both are set, `ELTMO_` wins.
  The image is now built as `eltmo:latest`.
* **Helm**: add `legacyNames: true` to your values and use the chart in `deploy/helm/eltmo` with your release's own
  name: [kubernetes.md](kubernetes.md#upgrading-from-datakiln).
* **Single VM**: run `install.sh` as before. It finds the old install and keeps its names and data.
* **Separate runner VMs** ([section 17](#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment)): the files in `deploy/vm/` now use `/srv/eltmo-data` and
  `/etc/eltmo/runner.env`. Keep your own copies as they are. If you start the control plane from the repository's
  `control-plane.compose.yml`, set `ELTMO_SHARED_DIR=/srv/datakiln-data` in `.env` first, or the app starts with an empty data folder.
* **Python on a server**: an existing `~/.datakiln` folder is still used.

**One install for all environments, or one install per environment.** Upgrade each install the
same way, one at a time, the lowest environment first (Development, then Staging, then
Production): each has its own app database, backup and version. With one install and runner pools,
upgrade the app first (it migrates), then the runners (the page lists any runner on another version).
Do not point two installs of different versions at the same database.

**Rolling back**

* **Release flagged without `needs-migration`**: start the previous image or tag. Nothing else.
* **Release with `needs-migration`**: its migrations only add things unless the CHANGELOG says
  `breaking`, so the previous version normally starts fine on the upgraded database and you can
  simply start the older image. If the older version refuses to start ("this database was changed by a
  newer Eltmo"), restore the backup taken before the upgrade: stop every app and runner, then
  `python -m app.backup list` and `python -m app.backup restore <file>-preupgrade-...` (check it first with
  `python -m app.backup verify <file>`), start the older image, then the runners. Changes made after the
  upgrade are lost with the restore, so decide quickly.
* The Helm chart: `helm rollback eltmo` returns to the previous image; add the restore step above if the schema blocks it.

For contributors: a database change is a numbered migration in `backend/app/migrations.py`, never an
edit of the old table definitions. `tests/test_migrations.py` fails a migration that drops, renames or
retypes anything, or adds a required column without a default, unless it is declared
`compatible=False` and the release is flagged `breaking`. `scripts/release.sh` checks and tags a release.

Never change `ELTMO_SECRET_KEY` during an upgrade. Installs from before the rename to Eltmo
keep working: `DBT_STUDIO_*` settings are still read when the `ELTMO_*` one is unset, and an
existing `~/.dbt-studio` folder is still used. People sign in again once.

## 14. Production checklist

- [ ] `ELTMO_SECRET_KEY` set, and stored safely apart from the backups
- [ ] PostgreSQL app database with snapshots; the bundled demo warehouse removed
- [ ] HTTPS, with `ELTMO_PUBLIC_URL` set to the `https://` URL
- [ ] SSO or GitHub sign-in, `ELTMO_ALLOW_SIGNUP=false` or a domain/org limit, then
      password sign-in off (Admin → Sign-in)
- [ ] Admin password changed from the example, admins named in `ELTMO_ADMIN_EMAILS`
- [ ] GitHub service account token saved; webhook set up if you use pull request CI
- [ ] Separate `dev`, `stage` and `prod` connections and environments, secrets in the store or a vault
- [ ] `prod` branch protected on GitHub (review required), and production on its own runner pool
- [ ] Backups copied off the server; a restore tried once
- [ ] Alerts (PagerDuty, Opsgenie, email or webhook) and metrics ([alerts.md](alerts.md))

## 15. Troubleshooting

**Start with the health check.** `curl <url>/api/health` returns, without signing in, whether
sign-in is on, which database the app uses (`postgres` or `sqlite`), which dbt executables it
found (`dbt`), the supported warehouses and whether the scheduler runs. Then read the
logs: `docker compose logs eltmo`, or `kubectl -n eltmo logs deploy/eltmo`.

| Symptom | Likely cause and fix |
| --- | --- |
| Sign-in loops back to the sign-in page | `ELTMO_PUBLIC_URL` is `https://` but the app is opened over plain `http://` (secure cookies are dropped), or the URL doesn't match the address in the browser. Set it to the exact URL people use. |
| GitHub or SSO says "redirect_uri mismatch" | The callback registered with the provider must be exactly `<ELTMO_PUBLIC_URL>/api/auth/oauth/github/callback` or `.../oidc/callback`. |
| SSO sign-in says "Ask an admin to add your account first" | `ELTMO_ALLOW_SIGNUP=false`: add the person on the Users page first, or allow sign-up. |
| No admin account | Open Eltmo and create one. The setup code is in the server's log; restart Eltmo to print it again. |
| Nobody can sign in after a change to single sign-on | Set `ELTMO_IGNORE_SAVED_SETTINGS=true` and restart, sign in with a password, correct Admin → Sign-in, remove the variable. |
| Saved passwords or tokens stopped working after a restart | `ELTMO_SECRET_KEY` changed, or it was never set and `/data/secret.key` was lost with the volume. Restore the old key, or enter the secrets again. |
| Can't clone or push a private repository | No GitHub token under Settings → Service account for jobs, or the token lacks Contents read/write for that repository. |
| Pull request CI never runs | The webhook can't reach `ELTMO_PUBLIC_URL` (check GitHub's "Recent deliveries"), the secret doesn't match, the Pull requests event isn't selected, or the comparison environment has never run a job. |
| Connection test fails | The server (or the pool's runner) can't reach the warehouse, or the dbt adapter isn't installed: check `executables` in `/api/health` and the image's `DBT_PACKAGES`. |
| `${vault:...}` / `${aws-sm:...}` reference can't be read | The process that runs dbt lacks the vault settings or cloud identity, or `boto3` / the Azure packages aren't installed in the image. |
| A job sits in "queued" forever | Its environment names a runner pool no runner serves. Check Admin → Runners and backups, start a runner for that pool, or clear the environment's runner pool. |
| Runs fail with "lost runner" | A runner stopped sending heartbeats for a minute (crash, OOM, network). On Kubernetes, check the run pod's events; raise `jobPod.resources` if it was OOMKilled. |
| Several app servers both run the scheduler, or runners can't see runs | They use SQLite or different databases. All servers and runners need the same PostgreSQL `ELTMO_DATABASE_URL` and the same `/data` volume. |
| KEDA doesn't scale runner pools | KEDA isn't installed, or it can't connect with the database URL (add `?sslmode=disable` if the database has no TLS). |
| Pods stuck in Pending on Kubernetes | No ReadWriteMany storage class, or no claim on the share in a runner pool's namespace (set `persistence.nfs` or the pool's `persistence.existingClaim`). |
| Nightly backup fails with "pg_dump is not installed" | An image older than this guide, or a local install: install the PostgreSQL client tools, or rely on your database's snapshots and set `ELTMO_BACKUP_SCHEDULE=off`. |
| Restore says "pg_restore reported errors" with `unrecognized configuration parameter "transaction_timeout"` | The image's client tools are newer than your PostgreSQL server (for example the PostgreSQL 16 in `docker-compose.yml`). That one setting is harmless and the rest is restored; check the other messages above it. |
| `dbt deps` / package install fails | The server or runner can't reach `hub.getdbt.com` or the package's git host. |
| Sources in another database aren't found (PostgreSQL) | PostgreSQL can't query across databases: see [Environments](#10-environments-dev-stage-and-prod). |

### High availability

Run more than one web replica behind a load balancer (the Helm chart defaults to two). All replicas
share the PostgreSQL app database and the `/data` volume, and what must be shared is:

- **Sign-in sessions, API rate limits and failed sign-in counts** live in the app database, so any
  replica can serve any request and limits hold across replicas.
- **One scheduler.** Replicas compete for a lease in the database; only the holder starts scheduled
  jobs, deploy-on-merge checks, backups and clean-up. If it dies, another takes over within about a
  minute. A due job is claimed with a compare-and-set, and a job never runs twice at once, even if
  two replicas try (the lowest run id wins).
- **Dedicated scheduler (optional).** Keep schedules away from web traffic: set `app.scheduler.dedicated: true`
  in the Helm values (two scheduler pods, one active), or run
  `python -m app.worker --scheduler-only` on a VM and set `ELTMO_SCHEDULER=off` on the web servers.
- **Git checkouts** on the shared volume are locked across processes, so two replicas never clone the same one together.
  The volume must be shared storage that supports file locks (NFS v4, EFS, Azure Files, ...).
- **Health checks.** `/api/health` is liveness (the process is up). `/api/ready` is readiness
  (the replica can reach the database); point a load balancer's health check at it.

SQLite can't be shared: high availability needs PostgreSQL (and a highly available PostgreSQL, such as a managed service).
Runs started by a replica that dies are marked lost within a minute and jobs can retry them.

## 16. All settings

Every setting is an environment variable. `.env.example` lists the common ones; the Helm chart
sets them through `env`, `extraEnv` and `extraEnvFrom`. Settings under the old `DBT_STUDIO_*`
names are still read.

### Settings in the app and on the server

An admin sets these in the app, and nobody has to restart anything:

| Where | What |
| --- | --- |
| **Admin → Sign-in** | single sign-on, GitHub sign-in, passwords on or off, new people, admins by email, session length, token lifetime |
| **Settings** | the public address, email (SMTP), SQL page limits, report cache, update check, queue timeout, Prometheus token |
| **Runners and backups** | backup schedule, how many to keep, the age that raises a warning, working folders |

Each has a variable in the table below as well. What is saved in the app wins, on every server and runner within
seconds. As long as nothing is saved the variable counts, and the page says so; **Use the server's values** goes
back to it. Secrets are stored encrypted and never shown, and have to be entered again when the address they
belong to changes. The audit log notes which settings changed, never their values. `python -m app.serversettings
list` shows what is saved, and `clear <NAME>` removes one.

These stay variables on purpose: what Eltmo needs to start (database, encryption key, data folder, `ELTMO_AUTH`
in the image), what belongs to one machine (runner pools, capacity, folders), and what protects the server from
someone who gets hold of an admin account (the backup upload command, calls to private networks, the content
security policy, vault credentials).

| Variable | Default | What it does |
| --- | --- | --- |
| `ELTMO_AUTH` | `none` locally, `on` in the image | `on` requires sign-in |
| `ELTMO_PUBLIC_URL` | `http://localhost:8000` | the URL people open; redirects, links, webhook URL |
| `ELTMO_SECRET_KEY` | generated into `<data dir>/secret.key` | encrypts every stored secret; never change it |
| `ELTMO_DATABASE_URL` | SQLite in the data folder | PostgreSQL URL for the app database |
| `ELTMO_DATA_DIR` | `~/.eltmo` (`/data` in the image) | checkouts, workspaces, profiles, backups |
| `ELTMO_LOG_STORE` | `file` | where run logs live: `file` (`ELTMO_LOG_DIR`, default `run-logs/` in the data folder, must be shared by all replicas and runners), `s3` (`ELTMO_LOG_S3_BUCKET`, `_PREFIX`, `_ENDPOINT`) or `db`; see runners.md |
| `ELTMO_DEMO_PROJECT` | off | `on` registers the retail demo at first start and runs `dbt seed` and `dbt build` into the PostgreSQL warehouse named by `PGHOST`, `PGPORT`, `PGUSER`, `PGPASSWORD`, `PGDATABASE` (use an empty database, never the app database) |
| `ELTMO_ADMIN_USER` / `ELTMO_ADMIN_PASSWORD` | | first admin, created at start-up (optional) |
| `ELTMO_ADMIN_EMAILS` | | emails that become admins on first sign-in |
| `ELTMO_DEFAULT_ROLE` | `viewer` | role of new GitHub/SSO users |
| `ELTMO_ALLOW_SIGNUP` | unset | `false` admits only people an admin added, `true` anyone; unset: not for GitHub without `ELTMO_GITHUB_ORG` |
| `FORWARDED_ALLOW_IPS` | private networks | proxies whose `X-Forwarded-*` headers are trusted; `*` only if nothing else can reach the app |
| `ELTMO_ALLOW_OPEN_SETUP` | | `true` lets the first visitor become admin without the setup code |
| `ELTMO_PASSWORD_LOGIN` | on | `false` turns password sign-in off |
| `ELTMO_IGNORE_SAVED_SETTINGS` | | `true` ignores the settings saved in the app (below) |
| `ELTMO_SESSION_HOURS` | `12` | sign-in lifetime |
| `ELTMO_GITHUB_CLIENT_ID` / `_SECRET` / `ELTMO_GITHUB_ORG` | | GitHub sign-in |
| `ELTMO_GITHUB_API_URL` | `https://api.github.com` | GitHub REST API base for pull requests; set it for GitHub Enterprise Server (`https://ghe.example.com/api/v3`) |
| `ELTMO_OIDC_ISSUER` / `_CLIENT_ID` / `_CLIENT_SECRET` / `_NAME` / `_ALLOWED_DOMAINS` / `_SCOPES` | | OpenID Connect SSO |
| `ELTMO_MAX_CONCURRENT_RUNS` | `4` | runs at once per server or runner |
| `ELTMO_SCHEDULER` | on | `off` stops the job scheduler in this process (use with a dedicated scheduler) |
| `ELTMO_EMBEDDED_RUNNER` | on | `off` makes a web-only server |
| `ELTMO_RUNNER_POOLS` | `default` | pools the embedded runner (or a runner without `--pools`) serves |
| `ELTMO_ENFORCE_ENV_POOLS` | `off` | `on`: stage and prod must name a runner pool, pools are not shared across kinds of environment, and a run with no online runner is refused ([environment-isolation.md](environment-isolation.md)) |
| `ELTMO_DEFAULT_POOL` | `default` | pool for IDE and workspace runs when enforcement is on (for example `dev`) |
| `ELTMO_POOL_KEY_<POOL>` | | a runner's key for one pool (`python -m app.worker pool-key <pool>` on the app server); a runner with this and no `ELTMO_SECRET_KEY` never holds the master key |
| `ELTMO_QUEUE_TIMEOUT_MINUTES` | `30` | a queued run nobody takes fails after this long (without enforcement) |
| `ELTMO_RUNNER_NAME` / `ELTMO_INSTANCE_NAME` | host name | stable names for runners and servers |
| `ELTMO_RUNNER_EXECUTOR` | `local` | `kubernetes` starts one Job per run |
| `ELTMO_K8S_JOB_TEMPLATE` / `ELTMO_K8S_NAMESPACE` | `/etc/eltmo/job-template.json` / own namespace | Kubernetes executor |
| `ELTMO_DRAIN_SECONDS` | `3600` | how long a stopping runner waits for its runs |
| `ELTMO_BACKUP_SCHEDULE` / `_DIR` / `_KEEP` | `0 3 * * *` UTC / `<data dir>/backups` / `14` | built-in backups |
| `ELTMO_UPGRADE_BACKUP` / `_KEEP` | `on` / `5` | verified backup before a database migration (`off` skips it); how many to keep |
| `ELTMO_UPDATER_DIR` / `ELTMO_UPDATER_HOST_DIR` | `/updater` / `./.updater` | the folder shared with the updater behind the Upgrade button: in the container / on the server (Compose; set by its installer) |
| `ELTMO_UPDATE_CHECK` / `_REPO` / `_TOKEN` | `on` / `sraghuvaran/eltmo` / none | the "latest release" lookup on Versions and upgrades (`off` for air-gapped installs) |
| `ELTMO_DLT_PYTHON` | the app's Python | Python used for dlt ingestion pipelines |
| `VAULT_ADDR`, `VAULT_TOKEN`, `VAULT_ROLE_ID`, `VAULT_SECRET_ID`, `VAULT_NAMESPACE` | | HashiCorp Vault (also read as `ELTMO_VAULT_*`) |
| `ELTMO_SMTP_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_FROM` / `_STARTTLS` | port `587`, STARTTLS on | email alerts |
| `ELTMO_SLA_CHECK_SECONDS` | `60` | how often freshness and deadline SLAs are checked |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_SERVICE_NAME`, `ELTMO_OTEL_LOGS` | logs on | OpenTelemetry metrics and logs |
| `ELTMO_METRICS_TOKEN` | | bearer token for `/api/metrics` (Prometheus) |
| `ELTMO_METRICS_PREFIX` | `datakiln` (the install files set `eltmo`) | what metric names start with ([alerts.md](alerts.md)) |
| `ELTMO_LOG_FORMAT` | text | `json` for one JSON object per log line |

---

## 17. Three VMs quick start (control plane + one runner VM per environment)

The smallest layout that keeps dev, stage and prod apart without Kubernetes. A **control plane**
VM runs the web app and the app database; each environment gets its **runner VM** (pool `dev`,
`stage`, `prod`) that runs its dbt and dlt jobs next to its own warehouse. Why this isolates
environments, and what it does not cover: [environment-isolation.md](environment-isolation.md).
On Kubernetes use the Helm chart instead ([kubernetes.md](kubernetes.md)).

```
 users ──https──▶ control plane VM (web app :8000, app database :5432, NFS export)
                         ▲  ▲  ▲   5432 + NFS, runners connect OUT, nothing connects to them
          dev runner VM ─┘  │  └─ prod runner VM ──▶ prod warehouse only
                  stage runner VM ──▶ stage warehouse only
```

Files used here: [`deploy/vm/control-plane.compose.yml`](../deploy/vm/control-plane.compose.yml),
[`deploy/vm/runner.compose.yml`](../deploy/vm/runner.compose.yml),
[`deploy/vm/runner.env.example`](../deploy/vm/runner.env.example) and
[`deploy/vm/runner.service`](../deploy/vm/runner.service) (no Docker).

### What the team does, in order

**1. Provision four VMs** (Linux, same private network): `dk-control` (2+ CPU, 4+ GB), and one runner
VM each for `dev`, `stage` and `prod` (size for your dbt load; 4 GB is a start). Give each a fixed
private IP. Create one warehouse database per environment with its own user (for example
`analytics_dev`, `analytics_stage`, `analytics_prod`); two environments cannot share a database.

**2. Make the image available.** Docker on every VM. Build it once from the repository root
(`docker build -t eltmo:latest .`) and push it to a registry your VMs can pull from, or build it on each VM.
Set `ELTMO_IMAGE` on the runner VMs if you use a registry name.

**3. Set up the shared data folder (NFS). This is required on plain VMs.** The web app and every
runner must see the same `/data` (git checkouts, workspaces, generated profiles, run state);
without it a runner cannot find the code the web app checked out. Cloud file services (EFS,
Filestore, Azure Files) work too; on plain VMs the control plane can be the NFS server:

```bash
# on dk-control
sudo apt install -y nfs-kernel-server
sudo mkdir -p /srv/eltmo-data && sudo chown 10001:10001 /srv/eltmo-data   # uid of the image's user
echo '/srv/eltmo-data 10.0.1.0/24(rw,sync,no_subtree_check)' | sudo tee -a /etc/exports   # your runner subnet
sudo exportfs -ra

# on every runner VM
sudo apt install -y nfs-common
sudo mkdir -p /srv/eltmo-data
echo 'dk-control:/srv/eltmo-data /srv/eltmo-data nfs defaults,_netdev 0 0' | sudo tee -a /etc/fstab
sudo mount -a && ls /srv/eltmo-data
```

Keep `chown 10001:10001` and the default `root_squash`: the image starts as root only to fix
ownership of a folder it doesn't own, which NFS refuses to do. Everything a runner VM mounts
is visible to all runners (no secrets are stored there); see the limits in
[environment-isolation.md](environment-isolation.md).

**4. Start the control plane.** On `dk-control`:

```bash
git clone https://github.com/sraghuvaran/eltmo.git && cd eltmo
cp .env.example .env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # a new master key
```

Edit `.env` (the file is read by the web app container; keep it `chmod 600`):

```
ELTMO_SECRET_KEY=<the key you just generated>      # master key: only on this VM, back it up
ELTMO_ADMIN_PASSWORD=...  APP_DB_PASSWORD=...  ELTMO_PUBLIC_URL=https://eltmo.example.com
ELTMO_EMBEDDED_RUNNER=off      # the web app runs no dbt
ELTMO_ENFORCE_ENV_POOLS=on     # stage/prod must name a pool; pools can't be shared across kinds
ELTMO_DEFAULT_POOL=dev         # the pool for IDE and workspace runs
APP_DB_BIND=10.0.1.10             # this VM's private IP, so runners can reach the app database
```

Change `APP_DB_PASSWORD` *before* the first `up`. Drop the demo `warehouse` service and the `PG*`
lines from `docker-compose.yml` as described in [section 4](#4-docker-compose-one-team-one-machine), then:

```bash
docker compose -f docker-compose.yml -f deploy/vm/control-plane.compose.yml up -d --build
docker compose logs -f eltmo
```

Put an HTTPS reverse proxy in front of port 8000, then sign in as the admin.

**5. Generate one key per pool.** Still on `dk-control`, once per pool (the key is derived from the
master key; running it again gives the same key):

```bash
for p in dev stage prod; do docker compose exec eltmo python -m app.worker pool-key $p; done
```

**6. Set up each runner VM.** On each of `dk-dev`, `dk-stage`, `dk-prod` (NFS already mounted, step 3; clone the repository there too, or copy just the `deploy/vm` folder):

```bash
sudo mkdir -p /etc/eltmo
sudo cp deploy/vm/runner.env.example /etc/eltmo/runner.env && sudo chmod 600 /etc/eltmo/runner.env
sudoedit /etc/eltmo/runner.env
```

Fill in only these, for the VM's own pool (example for prod):

```
ELTMO_DATABASE_URL=postgresql://studio:<APP_DB_PASSWORD>@10.0.1.10:5432/studio
ELTMO_RUNNER_POOLS=prod
ELTMO_RUNNER_NAME=prod-vm-1
ELTMO_POOL_KEY_PROD=dkp1_...        # the prod key from step 5; no ELTMO_SECRET_KEY on a runner
```

The key variable is `ELTMO_POOL_KEY_` plus the pool name in capitals (`_DEV`, `_STAGE`, `_PROD`).
A runner without `ELTMO_SECRET_KEY` refuses to start unless it holds the key of every pool it
serves. Then start it, with Docker (copy `deploy/vm/runner.compose.yml` to the VM):

```bash
docker compose -f runner.compose.yml up -d && docker compose -f runner.compose.yml logs -f
```

or **without Docker**: install Python 3.10+, git and dbt with your adapter, check out the repository in
`/opt/eltmo`, create a venv with `pip install -r backend/requirements.txt dbt-core dbt-postgres`
(add dlt packages if you ingest), create the user with `sudo useradd --uid 10001 -m eltmo` (same uid as
the NFS owner), set `ELTMO_DATA_DIR=/srv/eltmo-data` in the env file, and either run
`cd backend && python -m app.worker --name prod-vm-1 --pools prod` or install
[`deploy/vm/runner.service`](../deploy/vm/runner.service) (`systemctl enable --now eltmo-runner`).
The log line `runner prod-vm-1 serving pools prod` means it is up.

**7. Lock down the network.**

| Who | Allowed in | Allowed out |
| --- | --- | --- |
| `dk-control` | 443 (the proxy) from users; **5432 only from the runner VMs**; NFS (2049, plus 111 for NFSv3) only from the runner VMs; SSH from your admin network | GitHub/SSO/Slack, the app's own needs |
| each runner VM | nothing, except SSH from your admin network | `dk-control` on 5432 and 2049; **its own warehouse only**; GitHub; the package index and `hub.getdbt.com`; DNS |
| each warehouse | only its own runner VM's address (and your BI tools) | |

The prod runner must not be able to reach the dev or stage warehouse, and the control plane none of the three.

**8. Point each environment at its pool, in the app.** Add each environment's connection first
([section 9](#9-warehouse-connections-and-secrets)), then **Environments → Edit → Runner pool**:
Development `dev`, Staging `stage`, Production `prod`. Save. With enforcement on, a stage or prod
environment without a pool, or two kinds of environment sharing one pool, is refused.

**9. Check Admin → Runners and backups.** Each runner shows online (heartbeat every 5 seconds; lost
after 60 silent seconds), and each pool shows the kind of environment using it and its queue. Then:

- run a job in each environment and watch it go to the right VM (the Runners page, or the run log);
- stop the prod runner (`docker compose -f runner.compose.yml stop`) and start a prod job: it must fail
  straight away with "No runner is online for the 'prod' pool". Start the runner again;
- take a backup with **Back up now**, copy it off the VM together with the master `ELTMO_SECRET_KEY`
  (set `ELTMO_BACKUP_UPLOAD_COMMAND` to do this nightly), and rehearse a restore as in
  [disaster-recovery.md](disaster-recovery.md). Runner VMs hold no state that needs a backup.

**Scaling a pool.** A pool can have as many VMs as you like. Give each new VM the same
`ELTMO_RUNNER_POOLS` and the same pool key, the same NFS mount and firewall rules, and a **unique**
`ELTMO_RUNNER_NAME` (runners are identified by name; two VMs with one name would show up as a single
runner and overwrite each other's heartbeat). Runs are shared out by the runners pulling from the queue:
each runner with a free slot (`ELTMO_MAX_CONCURRENT_RUNS`, default 4) takes the oldest waiting run of its
pools, and the database makes sure only one runner gets a given run. So there is no manual assignment and
the busier VM simply takes fewer. A VM that disappears has its runs marked failed after 60 seconds
(jobs with retries retry them); the other VMs keep serving the pool. Total capacity of a pool is the
sum of its VMs' capacities, and the stage/prod isolation is unchanged because every VM holds only that pool's key. Upgrades: pull the new image, restart the control plane first,
then the runners ([section 13](#13-upgrading-and-rolling-back)). Day-to-day: [runners.md](runners.md).

## 18. One VM with Kubernetes (k3s) quick start

One Linux VM (2+ CPU, 4+ GB RAM, 40+ GB disk; 8 GB if you run real dbt loads) runs a lightweight
Kubernetes (k3s), the app, a bundled PostgreSQL app database, and **one runner pool per
environment** (`dev`, `stage`, `prod`). Each dbt/dlt run is its own pod (Kubernetes executor), so
runs can't starve the web app. It is the same Helm chart as [section 5](#5-kubernetes-with-the-helm-chart),
so you can move to a bigger cluster later without changing how you work.

**Install** (as root, from a checkout of this repo; DNS for the host should point at the VM):

```bash
sudo ./deploy/single-vm/install.sh --host eltmo.example.com --tls letsencrypt --email you@example.com
```

Options: `--tls none` (default, plain HTTP, e.g. by IP), `--tls secret:<name>` (your own TLS
Secret), `--image repo:tag` (use a pushed image instead of building on the VM),
`--values file.yaml` or `deploy/single-vm/values.local.yaml` (your overrides: SSO, `env:` ...),
`--addons "name"`, `--no-k3s` (use an existing cluster). Open ports 80 and 443 (and 22).
The script installs k3s, helm, Docker (to build the image), and cert-manager when asked.

**Then**: open the URL, create the admin, add a connection per environment, and point each
environment at its pool (Environments → Edit → Runner pool: `dev`, `stage`, `prod`;
[section 17](#17-three-vms-quick-start-control-plane--one-runner-vm-per-environment) explains
enforcement). Everything runs on one node, so pools share the node's CPU; they are separate
pods, not separate machines. For stronger isolation of prod see
[environment-isolation.md](environment-isolation.md).

**Upgrade**: the Upgrade button ([section 13](#the-upgrade-button)), or `git pull` and run the same install command again (helm upgrades in place).
**Back up**: `sudo ./deploy/single-vm/backup.sh` writes the app database, the secret key and the
data folder to `/var/backups/eltmo`. Copy it off the VM; it contains secrets.
**Remove**: `sudo ./deploy/single-vm/uninstall.sh` (`--all` also removes k3s and all data).

**Growing later**
- *More runner capacity*: join extra VMs as k3s agents (`curl -sfL https://get.k3s.io |
  K3S_URL=https://<server>:6443 K3S_TOKEN=<token from /var/lib/rancher/k3s/server/node-token> sh -`),
  label them (`kubectl label node <n> pool=prod`) and set `nodeSelector`/`jobPod.nodeSelector` on a
  pool in `values.local.yaml`. Pods on other nodes can't mount the single-node `local-path`
  volume, so first move `/data` to shared storage: set `persistence.nfs` (or an RWX
  `storageClass`) and re-run the install.
- *Managed database*: set `postgresql.enabled: false` and `database.url`.
- *Autoscaling pools*: install KEDA and set `autoscaling` per pool ([kubernetes.md](kubernetes.md)).
- *Other stateful services* (a cache, queue, or a graph database if you ever need one): put
  manifests in `deploy/single-vm/addons/<name>.yaml` and install with `--addons name`
  (the chart's `extraObjects`). Eltmo itself needs no graph database today.

**Tested**: the chart with these values, a run as a pod, and the Upgrade button (a good release, and a broken one that
restored the backup) on k3s 1.31 in a container, with a smaller test image. `install.sh` itself has **not** been run on a real VM; expect to fix
small issues on the first real install.
