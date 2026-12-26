# Deploying Eltmo for a team

For a step-by-step install (local, Docker Compose, Kubernetes, backups, upgrades and
troubleshooting), start with **[install.md](install.md)**. This page is the reference for
running Eltmo as a shared platform: people sign in, each developer gets
their own workspace, and scheduled jobs build production.

## How it fits together

```
                 ┌──────────── Eltmo (one container) ────────────┐
 browser ──────▶ │ web app + API   ─ sign-in (password, GitHub, SSO)  │
 Airflow / CI ─▶ │ (API tokens)    ─ roles and audit log              │
                 │                 ─ job scheduler (cron, job DAGs)   │──▶ warehouse
                 │ /data           ─ main checkout of each project    │    (PostgreSQL,
                 │                 ─ one workspace per developer      │     DuckDB)
                 └────────┬───────────────────────────────────────────┘
                          ▼
                 PostgreSQL for the app's own data (users, runs, jobs, audit)
```

* **Main checkout.** The folder a project was registered from (or the clone the app made).
  Viewers browse it, and jobs run there. Jobs pull the latest commits before each run.
* **Workspaces.** The first time a developer opens a project, Eltmo clones the main
  checkout into `/data/workspaces/<project>/<username>`. Their branches, edits and dev
  builds stay there. **Settings → Start over from main** throws a workspace away.
* **Per-developer schemas.** Every dbt command gets `ELTMO_WORKSPACE` (the username,
  or `main` for jobs) and `ELTMO_USER` in its environment, so a profile can keep each
  developer's builds apart:

  ```yaml
  schema: "{{ 'analytics' if env_var('ELTMO_WORKSPACE', 'main') == 'main' else 'dbt_' ~ env_var('ELTMO_WORKSPACE') }}"
  ```

  DuckDB projects with a relative `path:` get one database file per workspace automatically.

## Quick start with Docker Compose

```bash
cp .env.example .env      # set ELTMO_SECRET_KEY and the database passwords at least
docker compose up -d
```

Open http://localhost:8000 and create the first admin. The compose file starts
Eltmo, a PostgreSQL database for the app, and a PostgreSQL warehouse (`analytics`)
to try things with. Point `PGHOST` and friends at your real warehouse when you're ready.

For several teams or production on Kubernetes (app replicas, runner pools per environment that
autoscale on the run queue, one pod per run), use the Helm chart instead: see
**[docs/kubernetes.md](kubernetes.md)**.

Add a project from a git URL (Projects → Add a project). For private repositories, an
admin saves a GitHub token under **Settings → Service account for jobs**.

## Settings


Eltmo was called DataKiln, and dbt Studio before that. Settings under the older `DATAKILN_*` and `DBT_STUDIO_*` names still work when the `ELTMO_*` name is not set, an existing `~/.datakiln` or `~/.dbt-studio` data folder is still used, and existing API tokens keep working. Passwords saved as `DATAKILN_SECRET_...` keep working too: each stored password is given to dbt under both names, so a `profiles.yml` with the old name does not have to change.

Sign-in, single sign-on, email, backups and the most used limits are set **in the app** by an admin: **Admin →
Sign-in**, **Settings**, and **Runners and backups**. Each also has an environment variable. What is saved in the
app wins; until something is saved, the variable counts, so an install set up with variables needs no change. See
[install.md](install.md#settings-in-the-app-and-on-the-server). The rest is environment variables only.
`.env.example` lists them with comments.

| Variable | What it does |
| --- | --- |
| `ELTMO_AUTH` | `on` requires sign-in (the Docker image's default). `none` is single-user local mode. |
| `ELTMO_PUBLIC_URL` | The URL people use. Needed for sign-in redirects and links in alerts. Use `https://` in production so cookies are marked secure. An admin can also set or change it in the app (setup guide, Settings > Address of this Eltmo); that saved value wins over the variable, and Reset goes back to it. |
| `ELTMO_SECRET_KEY` | Encrypts stored secrets (GitHub tokens, warehouse passwords, alert keys). Set it once and never change it. |
| `ELTMO_DATABASE_URL` | `postgresql://…` for the app's own data. Without it the app uses SQLite in `/data`. |
| `ELTMO_ADMIN_USER` / `_PASSWORD` | Creates the first admin at start-up. Optional: without them the first admin is created in the browser, with the setup code from the server's log (no code on localhost). |
| `ELTMO_DEFAULT_ROLE` | Role for people who sign in with GitHub or SSO the first time (default `viewer`). |
| `ELTMO_ADMIN_EMAILS` | Emails that become admins on first sign-in. |
| `ELTMO_ALLOW_SIGNUP` | `false` lets in only people an admin added first; `true` lets in anyone who signs in. Unset: GitHub sign-in without `ELTMO_GITHUB_ORG` creates no new accounts. |
| `FORWARDED_ALLOW_IPS` | Proxy addresses (comma separated, CIDR ok) whose `X-Forwarded-*` headers are trusted. Default: loopback and private networks. `*` trusts everyone, only behind a proxy you control. |
| `ELTMO_CSP` | `enforce` (default) blocks scripts that are not from the app, `report` only logs, `off` drops the policy. |
| `ELTMO_PASSWORD_LOGIN` | `false` turns password sign-in off once SSO works. |
| `ELTMO_MAX_CONCURRENT_RUNS` | How many dbt processes may run at once (default 4). |
| `ELTMO_SCHEDULER` | `off` stops the job scheduler in this process. |
| `ELTMO_SESSION_HOURS` | How long a sign-in lasts (default 12). |
| `VAULT_ADDR`, `VAULT_TOKEN` | Read secrets from HashiCorp Vault by reference. See [secrets.md](secrets.md). |
| `ELTMO_SMTP_HOST` (and `_PORT`, `_USER`, `_PASSWORD`, `_FROM`) | Email alerts. See [alerts.md](alerts.md). |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Send metrics and logs to an OpenTelemetry collector. |
| `ELTMO_METRICS_TOKEN` | Bearer token for scraping `/api/metrics` with Prometheus. |
| `ELTMO_LOG_FORMAT` | `json` for one JSON object per log line. |

## Sign-in

**Passwords** work out of the box. Admins add people on the **Users** page.

**GitHub.** Create an OAuth app at <https://github.com/settings/developers> (or in your
organization's settings) with the callback URL
`<public URL>/api/auth/oauth/github/callback`, then enter its client ID and secret under
**Admin → Sign-in**. Name your organization there to let in only its members. People who sign in
with GitHub, or connect GitHub from their **Account** page, push and open pull requests as
themselves.

**SSO with OpenID Connect** (Google Workspace, Okta, Microsoft Entra ID, Keycloak, Auth0…).
Register a web application with the redirect URI
`<public URL>/api/auth/oauth/oidc/callback`, then enter the issuer address (for example
`https://accounts.google.com`), client ID and secret under **Admin → Sign-in**, save, and press
**Test sign-in**. Limit who gets in with the allowed email domains.

## Roles

| | Consumer | Viewer | Steward | Developer | Admin |
| --- | :-: | :-: | :-: | :-: | :-: |
| Catalog, lineage, metrics, glossary, monitor and govern pages (consumers: Production only) | ✓ | ✓ | ✓ | ✓ | ✓ |
| Runs, jobs, observability | | ✓ | ✓ | ✓ | ✓ |
| Read-only SQL, masked and audited (consumers: Production only) | ✓ | ✓ | ✓ | ✓ | ✓ |
| Edit governance metadata (owners, certification, PII tags, glossary) in any environment | | | ✓ | ✓ | ✓ |
| Edit files, run dbt, Git (in their own workspace) | | | | ✓ | ✓ |
| Trigger jobs (Production: admins only), create API tokens | | | | ✓ | ✓ |
| Projects, connections, Staging and Production job definitions | | | | | ✓ |
| Users, audit log, service account settings | | | | | ✓ |

A **consumer** is a business user: Production only, read-only SQL that is masked and audited. A
**steward** keeps the metadata (owners, certification, PII tags, glossary, deprecations) without code
access; their edits are audited and stored as an overlay, while code, schema and checks change through
pull requests. See [environments-roles.md](environments-roles.md).

### Roles per project and environment, and teams

The table above is each person's **global** role. Admins create **teams** on the Users page.
On a project's **Access** page, a project admin gives a person or team a role for the whole
project or for one environment:

- an environment grant wins over a project grant, which wins over the global role, so
  someone can be a developer in Development but only a viewer in Production (they can't run
  Production's jobs);
- a grant can raise a role as well as lower it, and a person in several teams gets the highest;
- a **project admin** manages that project's jobs, environments, connections and access, but
  not users, teams, global settings or other projects;
- **restricted** projects are hidden from everyone without a grant. Global admins see all.

### Reviews happen on the pull request

Job runs never wait for a sign-off in Eltmo. Code reaches Staging and Production through pull
requests, so that is where the review goes: protect the `stage` and `prod` branches on GitHub
(for example, require an approving review on `prod`). Once the code is merged, jobs run it. Only
admins can run Production jobs by hand.

### Deployment history

Every job run in a staging or production environment records the commit it ran, the commits and files since the previous successful run and who started it, plus changes to the environment's settings and the project's access. The **Deploy** page's **History** link lists them, and pull requests carry the review.

## Environments

An environment pairs a git branch with its own database connection (a dbt target), plus dbt vars,
environment variables and encrypted secrets. Admins manage them under **Environments**.

| Kind | Branch | Database | Who builds it |
| --- | --- | --- | --- |
| Development | each developer's own branch | the development connection, with each developer's own user, password and schema | developers, in their own workspace |
| Staging | e.g. `stage` | e.g. a `stage` connection | jobs assigned to Staging |
| Production | usually `main` | e.g. a `prod` connection | jobs assigned to Production |

- Staging and production each get their own checkout of their branch under
  `<data dir>/environments/<project>/<environment>`. A job assigned to an environment pulls that
  branch, builds with its connection, vars and secrets, and saves its manifest to compare changes with.
- The **environment picker** in the top bar chooses which environment the data pages (Catalog,
  Lineage, SQL, Metrics, Monitor, Govern) and the Jobs and Runs lists show: what that environment's
  jobs last built. Those views are read-only; code changes go through a branch and a pull request.
  Develop, Git and Deploy ignore the picker: they always work on your own branch, and Deploy shows
  every environment as a lane. See [environments-roles.md](environments-roles.md).
- **Environment layout is your choice.** Run one install for all environments, or one locked install
  per environment (`ELTMO_ENVIRONMENT`), and add as many pre-production environments as you
  need between Development and Production.
- **Your development credentials** (on the Environments page) let each developer use their own
  warehouse user and schema, such as `dbt_<username>`. Passwords are encrypted in the app database
  and passed to dbt as environment variables, never written to disk.
- **Developers rebuild what they select.** Develop has no "defer to production" option: a build
  creates every selected model (and anything it needs) in Development: in your own schema when you have set one under Your
  development credentials, else in the shared one.
- **Recommended: every environment loads its own raw data.** Each environment has its own
  database, and dlt ingestion runs in Development, Staging and Production, so each database is
  self-contained and sources need no special handling. Development can load a sample or a shorter
  history to stay fast and cheap. This is the default on PostgreSQL, which has no cross-database
  queries.
- **Optional, where the warehouse allows it:** point the dev sources at the production database
  and keep the target on dev, e.g. `database: "{{ var('source_db', target.database) }}"` in the
  source YAML. That works on Snowflake, BigQuery and Redshift, and on DuckDB with `attach`. It
  does not work on PostgreSQL.

## Pull request CI (Slim CI)

Every pull request can be built before it merges. Eltmo checks out the pull request,
builds what changed, its children and everything they need (`dbt build --select
+state:modified+ --state <production state>`) into a schema of its own (`dbt_ci_pr_<number>`).
Nothing is deferred to production: unchanged parents are rebuilt in the CI schema. It then reports:

- **Impact:** what was added, changed or removed and why (code, config, contract, columns,
  docs, a macro it uses), everything downstream (models, exposures, metrics, semantic models),
  how many tests are affected, and changes that may break consumers, such as a documented
  column removed from a model other models read.
- **Data diff:** for each changed model, row counts in production and in the pull request,
  columns added and removed and, when the model has a column with a `unique` test, rows
  added, removed and changed and how many values changed in each column.
- A **commit status** and one **pull request comment**, updated on every push (needs a GitHub
  token under Settings).

Set it up under **Pull request CI**, then Settings (admins):

1. Pick the environment to compare with (Production by default). It must have run a job once,
   so its state exists.
2. Pick the connection CI builds with. Its database must hold the sources the models read (on
   Postgres, sources in another database cannot be queried).
3. Eltmo looks for open pull requests every minute, so no webhook is needed. For instant
   starts, optionally make a webhook secret and add a GitHub webhook: payload URL
   `<ELTMO_PUBLIC_URL>/api/github/webhook`, content type `application/json`, that secret,
   and the **Pull requests** event. Draft pull requests run once they are ready for review.
   See [pr-checks.md](pr-checks.md).
4. Optionally pick a job to run when a pull request merges, e.g. one that deploys production.

When a pull request closes, its CI schemas and checkout are dropped. A newer push to the same
pull request cancels the CI run still going for the older one. Developers can also check the
impact of their own branch on the Git page before opening a pull request, and anyone can start
a CI run for a branch or pull request number by hand.

## Code quality and packages

- **Linting** uses SQLFluff (installed with the app). Without a `.sqlfluff` in the project,
  Eltmo uses the jinja templater with dbt's builtins and the project's macros, in the
  dialect of the project's warehouse; add a `.sqlfluff` to choose your own rules, or the dbt
  templater (install `sqlfluff-templater-dbt`). Format applies SQLFluff's fixes to the editor;
  nothing is saved until you save.
- **Team rules:** Code quality → Team rules edits the project's `.sqlfluff` (dialect, templater, keyword
  case, line length, which rules are on) and `.sqlfluffignore`. SQLFluff validates the file before it is
  written. The file lives in the repo, so commit it from the Git page and the whole team, CI and jobs
  share it. Every violation shows what it means and how to fix it, in the editor, on the Quality page and
  in the pull request comment. Fixable ones can be fixed per rule, per file or project-wide (written to
  your workspace; review on the Git page).
- **CI:** pull request runs lint the changed models with the PR's own `.sqlfluff` (SQL style tab and
  comment table). Turn on "Block on style problems" in the CI settings to fail the commit status.
- **Project checks** read the manifest (run `dbt parse` once) and need no package.
- **Packages:** edits go to packages.yml in the developer's workspace; Install runs `dbt deps`,
  which needs hub.getdbt.com (and any git hosts) reachable from the server.

## Explore (dbt Semantic Layer)

The Explore page puts the project's dbt metrics together by drag and drop: see **[docs/explore.md](explore.md)**. It uses
MetricFlow (the `dbt-metricflow` package, installed with the app) and reads `target/semantic_manifest.json`, so
build the project or run a job first. Queries run on the connection of the environment being viewed: viewing
Production queries Production. BI tools and scripts can query the same metrics over an API:
see **[docs/semantic-layer.md](semantic-layer.md)**.

## Jobs and orchestration

A job is an ordered list of dbt steps (`deps`, `seed`, `build --select …`, `source freshness`,
…) with:

* a **cron schedule** in a time zone, and/or **dependencies on other jobs** (also in other
  projects), which makes a DAG of jobs: a job starts once all the jobs it depends on succeed;
* **retries** per step, a **time limit**, and **alerts** to a Slack/Teams/any JSON webhook;
* exactly one **environment** (a job belongs to one environment; Staging and Production jobs are YAML files in `.eltmo/jobs/` that are reviewed on a pull request, see [jobs-as-files.md](jobs-as-files.md)).

A job never runs twice at the same time, and at most `ELTMO_MAX_CONCURRENT_RUNS` dbt
processes run at once across the server.

### Triggering jobs from other tools

Create an API token on your **Account** page, then:

```bash
curl -X POST -H "Authorization: Bearer $ELTMO_TOKEN" $URL/api/jobs/<id>/trigger
curl -H "Authorization: Bearer $ELTMO_TOKEN" $URL/api/job-runs/<job run id>
```

### Exporting to Airflow

**Jobs → Export to Airflow** downloads a Python file with one Airflow DAG per job:

* **Airflow runs dbt (Cosmos).** Uses [Astronomer Cosmos](https://github.com/astronomer/astronomer-cosmos)
  so every model and test is its own Airflow task. Copy the dbt project and `profiles.yml`
  to your Airflow workers and set `DBT_PROJECT_PATH_<PROJECT>` and `DBT_PROFILES_YML_<PROJECT>`.
* **Airflow triggers Eltmo.** Airflow keeps the schedule and calls Eltmo's API to
  run the job, so dbt keeps running here. Set `ELTMO_URL` and `ELTMO_TOKEN` on the
  workers.

Dependencies between jobs become Airflow assets (datasets in Airflow 2), so the DAG of
jobs carries over. Works with Airflow 2.4+ and 3.

## Runners, backups and several servers

Runs go through a queue in the app database. Each server runs the `default` pool itself;
environments can name another pool (e.g. `prod`) served by a separate runner inside that network
(`python -m app.worker --pools prod`). Several servers can share one PostgreSQL app database and
elect a leader for the scheduler. The app database is backed up nightly. See
**[docs/runners.md](runners.md)** for runners, high availability, backups and the restore runbook.

## Secrets, alerts and telemetry

Warehouse passwords and keys are stored encrypted, never in `profiles.yml`, or read from
HashiCorp Vault, AWS Secrets Manager or Azure Key Vault by reference
(**[docs/secrets.md](secrets.md)**). Jobs and freshness SLAs page PagerDuty, Opsgenie, email or a
webhook, and metrics and logs go to any OpenTelemetry collector (**[docs/alerts.md](alerts.md)**).
Health scores, the performance advisor and cost tracking are described in **[docs/health.md](health.md)**. Model templates and the business glossary are in **[docs/templates-glossary.md](templates-glossary.md)**.

## Operations

* **Scaling.** One server is enough for most teams: raise `ELTMO_MAX_CONCURRENT_RUNS` and
  give it a bigger machine. For more, run several servers on one PostgreSQL database (they elect a
  leader for the scheduler) and separate runners per pool ([runners.md](runners.md)), or use the
  Helm chart ([kubernetes.md](kubernetes.md)).
* **Back up** the app database and the `/data` volume (it holds checkouts and workspaces;
  everything in it can be re-cloned, except uncommitted work in workspaces).
* **Put it behind HTTPS**, for example a load balancer or a reverse proxy such as Caddy or
  nginx, and set `ELTMO_PUBLIC_URL` to the https URL.
* **Audit log.** Every change made through the app (sign-ins, runs, edits, commits, pushes,
  job and user changes, failed sign-ins) is on the **Audit log** page and in the
  `audit_log` table.
* A restart marks runs that were in progress as failed.
