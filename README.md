# Eltmo

A self-hosted web app for building, shipping and watching data pipelines with **dlt** (extract and load) and **dbt Core** (transform), for small and medium teams.

Eltmo is an independent open-source project licensed under [Apache-2.0](LICENSE) (third-party notices: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)), not affiliated with or endorsed by dbt Labs. dbt, dbt Core and dbt Cloud are trademarks of dbt Labs, LLC.

## See it

All of this is the sample project, which you can add with one click after installing. The data is made up.

![Home shows every model as a square: one is failing, and the ones that read from it are outlined](docs/images/home.png)

**Write a model and see its rows.** Columns complete as you type; Preview runs the SQL before you save.

![Adding a column to a model in the editor and previewing the result](docs/images/develop.gif)

**Follow one column through the project.** Where a number comes from, and what breaks if you change it.

![Tracing the net_revenue column across eleven tables in the lineage graph](docs/images/lineage.gif)

**Find out what broke, and who it reaches.** From Home to the failing test in two clicks.

![Going from Home to the list of issues and to the model with the failing test](docs/images/issue.gif)

**Answer a question without SQL.** Metrics from your dbt project, split any way you like.

![Charting revenue by month and splitting it by sales channel](docs/images/explore.gif)

| Jobs, with their history per environment | Data products, explained for the people who use them |
|---|---|
| ![The daily build job in Production and its last six runs](docs/images/jobs.png) | ![The Sales data product: what it is for, who it is for and the questions it answers](docs/images/product.png) |

## What it does

Eltmo is one place for a small or medium team to **load, transform, ship and watch** its data: dlt for extract and load, dbt Core for transformation, git for review, and jobs to run it all, with no extra infrastructure to set up.

**Build**
- **Develop (in-app IDE):** file tree, editor with autocomplete for `ref`, `source`, columns and macros, **Preview** (Ctrl+Enter), Compile, SQLFluff lint and format, a **Run dbt** panel (pick a command and what to run it on, live output, History), guided new-model builder, templates and scaffolding wizards (staging for a whole schema, unit tests, incremental, snapshots). Compare your branch to Production before you ship.
- **Ingestion with [dlt](https://dlthub.com):** pipelines are Python files in the repo's `ingest/` folder. A no-code source gallery or templates get you started; the IDE becomes a Python IDE for them (checks, test loads, secrets, requirements). Lineage runs API, pipeline, raw tables, models. See [docs/ingestion.md](docs/ingestion.md).
- **Connections:** PostgreSQL, DuckDB, Redshift, BigQuery, Snowflake and Databricks. Eltmo writes `profiles.yml`, keeps secrets encrypted or in a vault. See [docs/warehouses.md](docs/warehouses.md).
- **Packages** with dbt Hub search, and pinned dbt and dlt versions per environment.

**Ship**
- **Environments:** one Development, one Production and any steps between (for example Staging), each with its own git branch and its own database. Pick your layout: one install for everything, or one locked install per environment (`ELTMO_ENVIRONMENT`).
- **Deploy:** code moves between environments only through pull requests, and a merge never runs anything by itself. The Deploy page shows each environment as a lane: open a pull request, merge, promote Staging to Production, or send one feature. The GitHub review is the approval. See [docs/deploying.md](docs/deploying.md).
- **Jobs:** steps (dlt loads, dbt commands) with cron, run-on-merge, data triggers or job chaining; retries, time limits, alerts, safe publishing (write, audit, publish). Staging and Production jobs are YAML files in `.eltmo/jobs/`, reviewed like code. API tokens and Airflow export for outside orchestration.
- **PR checks:** Eltmo builds what a pull request changes in its own schema and posts impact analysis and a data diff, with no GitHub Actions needed ([docs/pr-checks.md](docs/pr-checks.md)).
- **Git:** branches, diffs, commit, conflicts, stash, from the browser. A per-repo deploy key and an optional GitHub App avoid personal tokens.

**Discover and watch**
- **Catalog and lineage:** search everything, markdown docs, live data preview, column-level lineage (parsed with [sqlglot](https://github.com/tobymao/sqlglot)), BI dashboards (Metabase, Superset, Power BI) in lineage, a read-only SQL page, and a MetricFlow metrics explorer.
- **Monitor:** run history, issues and incidents, freshness and sync health, alerts to Slack, Teams, email, PagerDuty or webhooks, [Elementary](https://github.com/elementary-data/dbt-data-reliability) and dbt-expectations data quality, profiling, health scores, cost and performance advice.
- **Govern:** owners, certification, PII tags and masking, ODCS data contracts, data products and usage, deprecations, business glossary, compliance reports and retention. Stewards edit metadata in Production without code access.

**Teams and operations**
- **Sign-in:** password, GitHub or any OpenID Connect provider, with SSO group mapping.
- **Roles:** consumer, viewer, steward, developer and admin, per project and per environment. Every developer gets their own workspace and schema. Audit log, API tokens, service accounts and usage limits.
- **Run it your way:** Docker Compose on one VM (the default for small teams), one VM with k3s, runner VMs per environment, or a Kubernetes Helm chart. Verified backups, tested restore runbook, numbered upgrades with automatic pre-upgrade backup ([docs/install.md](docs/install.md)).

## Getting started

Follow **[docs/getting-started.md](docs/getting-started.md)**: install, add your project, load data with dlt, build with dbt, and deploy to Production. The full list of pages is in the **[documentation index](docs/index.md)**.

```bash
git clone https://github.com/sraghuvaran/eltmo.git && cd eltmo
cp .env.example .env    # set ELTMO_SECRET_KEY, APP_DB_PASSWORD, WAREHOUSE_PASSWORD, ELTMO_PUBLIC_URL
docker compose up -d --build
```

Open http://localhost:8000 and create the first admin. The setup guide opens by itself and offers a sample project to look around in. To try Eltmo without Docker, see [Running it on your own machine](#running-it-on-your-own-machine).

## Architecture

```
frontend/   React + TypeScript (Vite), React Flow for graphs, CodeMirror editor
backend/    FastAPI. Reads manifest.json / catalog.json / run_results.json, runs the
            dbt CLI as a subprocess, schedules jobs, and stores users, runs and jobs
            in SQLite or PostgreSQL
examples/   retail_demo (104 models) and sample_shop, on DuckDB and PostgreSQL
docs/       getting-started.md and index.md to start; install.md, deploy.md, kubernetes.md for running it; e2e-tests.md: the Playwright suite in e2e/
deploy/     helm/eltmo: Helm chart; single-vm, vm and updater: one-VM and multi-VM installs, and upgrades
```

The backend never imports dbt. It runs the CLI you choose, so it works with whichever dbt Core version you install. App data (cloned repos, workspaces, and SQLite unless `ELTMO_DATABASE_URL` points at PostgreSQL) lives in `~/.eltmo`, or in `ELTMO_DATA_DIR` if set.

## Running it for a team

**[Installation and deployment guide](docs/install.md)**: prerequisites, local, Docker Compose, one-VM k3s, multi-VM and Kubernetes installs, sign-in and SSO, GitHub, secrets, environments, runner pools, backups, upgrades and troubleshooting. Docker Compose on one VM is the recommended setup for a small team. Neither the Compose-on-a-VM nor the k3s single-VM install has been run on a real VM yet, so expect small fixes on the first install. On a bigger cluster use the Helm chart ([docs/kubernetes.md](docs/kubernetes.md)). [docs/deploy.md](docs/deploy.md) covers sign-in, roles, environments and operations.

Upgrading is versioned: see [CHANGELOG.md](CHANGELOG.md) and [docs/install.md section 13](docs/install.md#13-upgrading-and-rolling-back).

## Running it on your own machine

Without any settings, Eltmo runs in single-user mode: no sign-in, and you are the admin. Requirements: Python 3.10+, Node 20+, and dbt with the adapters you use. For example:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements.txt dbt-core dbt-postgres dbt-duckdb   # add dbt-redshift / dbt-bigquery as needed

cd frontend && npm install && npm run build && cd ..
cd backend && uvicorn app.main:app --port 8000
```

Open http://localhost:8000. For frontend development, run `npm run dev` in `frontend/` (it proxies `/api` to port 8000).

Eltmo supports dbt Core only (dbt Fusion is not supported).

### Try the 100-model demo

`examples/retail_demo` is a realistic project for a fictional outdoor retailer: 21 sources, 104 models, about 90 tests, contracts, 7 owner groups, metrics and exposures. It runs on DuckDB and PostgreSQL. With the app running:

```bash
python examples/retail_demo/scripts/simulate_history.py
```

This registers the project and runs 8 dbt commands through the app, including one with simulated bad data, so every page has something to show. See [its README](examples/retail_demo/README.md) for a demo script.

### Try the small sample project

Add `examples/sample_shop` as a local project, then run `build` from **Develop**. The `dev` target uses DuckDB. The `postgres` target reads `PGHOST`, `PGUSER`, `PGPASSWORD` and `PGDATABASE` (defaults `localhost` / `dbt` / `dbt` / `sample_shop`).

### Turn on Elementary

Add to `packages.yml`:

```yaml
packages:
  - package: elementary-data/elementary
    version: [">=0.18.0", "<0.19.0"]
  - package: metaplane/dbt_expectations
    version: [">=0.10.0", "<0.11.0"]
```

and to `dbt_project.yml`:

```yaml
models:
  elementary:
    +schema: elementary
```

Then run `deps`, `run --select elementary`, and your usual `build`. The **Observability → Data quality** tab finds the Elementary schema on its own. Elementary does not work on DuckDB; use it on PostgreSQL or another supported warehouse.

## Tests

```bash
pip install -r backend/requirements-dev.txt
cd backend && pytest
```

The tests run real dbt builds on DuckDB. The PostgreSQL tests run when a server is reachable with the `PG*` variables above; they also run the team tests with PostgreSQL as the app database (`TEST_APP_DATABASE_URL`, default `postgresql://dbt:dbt@localhost:5432/studio_test`).

## Security notes

Eltmo runs dbt commands and edits files on the machine that hosts it. Turn sign-in on (`ELTMO_AUTH=on`, the Docker default) whenever more than one person can reach it.

- Passwords are hashed with scrypt; sessions are random tokens stored hashed, in HttpOnly SameSite cookies; repeated failed sign-ins are throttled.
- Requests from the browser that change anything need a custom header, which blocks cross-site request forgery. API tokens are stored hashed and can expire.
- GitHub tokens are encrypted at rest with `ELTMO_SECRET_KEY`, sent to git only as a per-command header, and removed from error messages. App secrets are removed from the environment dbt runs in.
- File access is limited to the project folder. dbt commands come from a fixed list, selectors are validated, and nothing runs through a shell.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md) and the [code of conduct](CODE_OF_CONDUCT.md). Found a security problem? [SECURITY.md](SECURITY.md) says how to report it in private. Eltmo is Apache-2.0 licensed ([LICENSE](LICENSE)); contributions are accepted under the [DCO](DCO).
