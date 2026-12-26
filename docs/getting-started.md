# Getting started

This page takes you from nothing to a pipeline running in Production: install Eltmo, add your
dbt project, load data with dlt, build models with dbt, and send the change through Staging to
Production. Each step links to the page with the details.

You need: a git repository with a dbt project (GitHub is best, since pull requests are how code
moves between environments), and a database for each environment (PostgreSQL, DuckDB, Redshift,
BigQuery, Snowflake or Databricks; see [warehouses.md](warehouses.md)).

## 1. Install

For one person trying it out, or a small team on one machine, use Docker Compose:

```bash
git clone https://github.com/sraghuvaran/eltmo.git && cd eltmo
cp .env.example .env     # set ELTMO_SECRET_KEY, APP_DB_PASSWORD, WAREHOUSE_PASSWORD, ELTMO_PUBLIC_URL
docker compose up -d --build
```

Open <http://localhost:8000> and create the first admin. On another address the page asks for the setup
code Eltmo printed in its log (`docker compose logs eltmo`). Single sign-on, email and backups are set up
in the app afterwards. Without Docker,
or for Kubernetes, see [install.md](install.md). Set `ELTMO_SECRET_KEY` once and keep it: it
encrypts the tokens and passwords Eltmo stores.

**Choose your layout.** One install can hold every environment (the default), or you can run one
locked install per environment by setting `ELTMO_ENVIRONMENT=production` (or `staging`,
`development`) on it. Start with one install; you can split later
([environments-roles.md](environments-roles.md#single-environment-installs)).

## 2. Run the setup guide

A new install opens the setup guide for admins ([onboarding.md](onboarding.md)). It walks through
GitHub access, adding your project, one warehouse connection per environment, and the
environments. Every step can be skipped and reopened later from **Setup guide** in the menu under your picture.

What it sets up, in case you do it by hand:

1. **Project.** Projects > Add a project, with a git URL (or a folder on the server). For a private
   repository press **Create deploy key**, add the public key on GitHub (repository Settings >
   Deploy keys, allow write access), or save a token ([git-workflow.md](git-workflow.md)).
2. **Connections.** Create one connection per environment, each pointing at its own database
   (for example `dev`, `stage`, `prod`). Passwords go in the encrypted store or a vault
   ([secrets.md](secrets.md)). Eltmo writes the `profiles.yml` entry.
3. **Environments.** A project has one **Development**, one **Production** and, if you want,
   steps in between such as **Staging** or QA. Each one pairs a git branch with its own
   connection. Two environments cannot share a database. Typical branches: `main` or `dev` for
   Development, `stage`, `prod`. Create the branches in git first
   ([environments-roles.md](environments-roles.md#choosing-your-environments)).

Add teammates under **Users** and give each a role (see [Roles](#roles) below).

## 3. Load data with dlt

Extract-and-load pipelines are Python files in the `ingest/` folder of your repo, next to the dbt
models ([ingestion.md](ingestion.md)).

1. Open **Build > Ingestion** and press **Add source** for the no-code gallery (REST API, database
   and other sources), or **New pipeline** to start from a template.
2. Put the source's credentials in the environment's secrets (**Environments**), named the dlt way
   (for example `SOURCES__GITHUB__TOKEN`).
3. Open the pipeline in **Develop**. It becomes a Python IDE: press **Run** to load into your
   development database, then look at the loaded tables and rows.
4. On the Ingestion page choose **Generate dbt sources** to write the dbt `sources` YAML and
   optional staging models for the tables that were loaded.

## 4. Build models with dbt

In **Build > Develop** you edit models, preview results (Ctrl+Enter), and run dbt from the **Run
dbt** panel: pick a command, what to run it on (the open model, with parents or children, a
selector), and press Run. Output streams in, and **History** keeps every run
([dbt-runner.md](dbt-runner.md)). Builds go to the Development connection, which developers share.
To never overwrite a teammate's tables, set a schema of your own once, under **Setup > Environments >
Your development credentials**. Add tests and docs in YAML, or use **New model** and **From template**.

**Catalog**, **Lineage** (down to columns, including the dlt API > pipeline > raw table path) and
**Compare to Prod** help you check the result before it ships.

## 5. Send the change to Production

Code moves between environments only through git, and **merging a pull request never runs
anything by itself** ([deploying.md](deploying.md)).

1. **Run > Deploy**, lane *Your work*: describe the change and press *Commit and open pull request*
   to the first environment after Development (Staging, if you have one).
2. Review and merge it (GitHub, or *Merge* in the lane). The code is now on the `stage` branch.
3. In the Production lane press *Promote Staging to Production* (everything Staging has), or
   *Send to Production* on one feature. That opens a pull request into Production's branch. The
   GitHub review on that pull request is the approval, and Eltmo's PR checks build what changed
   and show the impact ([pr-checks.md](pr-checks.md)).
4. Merge it. Production's code is updated.

## 6. Run it on a schedule

Jobs do the running ([deploying.md](deploying.md#jobs), [jobs-as-files.md](jobs-as-files.md)). A job
has steps (a dlt load, then `deps`, `build`, `source freshness`...), belongs to exactly one
environment, and has a trigger: a cron schedule, *run when the branch changes*, after another job,
by hand, or from the API.

- In **Development**, create the job in the app (**Run > Jobs**), test it, and press **Save as
  file**. Commit and promote that file like any other change.
- In Staging and Production the job is the YAML file in `.eltmo/jobs/` on that environment's
  branch, so the pull request is the review. Merging adds it; the Jobs page shows it.
- Each environment loads its own raw data with its own dlt steps, so every database is
  self-contained. Start dbt jobs with a `deps` step if the project uses packages.

Failures are explained on the run page with a retry or resume button, and alerts go to Slack,
Teams, email, PagerDuty or a webhook ([alerts.md](alerts.md)).

## 7. Let others use the data

Business users get the **Consumer** role: they see Production only (Catalog, Lineage, Metrics,
read-only SQL, Glossary, Monitor and Govern pages). **Data stewards** can edit owners,
certification, PII tags and glossary terms in Production without code access. See
[Roles](#roles).

## Roles

Set globally, per project, or per environment (for example developer in Development, viewer in
Production). A higher role includes the lower ones.

| Role | Can |
| --- | --- |
| Consumer | Production only: browse Catalog, Lineage, Metrics, Glossary, Monitor and Govern pages; read-only, masked, audited SQL. |
| Viewer | Look at everything in the environments they are allowed to see, explore metrics, and run read-only, masked, audited SQL there. |
| Steward | Viewer, plus edit governance metadata (owners, certification, PII tags, glossary, deprecations) in any environment. Audited. |
| Developer | Write code and run dbt in their own workspace, use Git and Deploy to open pull requests, run Development jobs (and Staging jobs by hand). |
| Admin | Everything: connections, environments, users, Staging and Production jobs, settings. Only admins run Production jobs by hand. |

Details: [deploy.md](deploy.md#roles), [environments-roles.md](environments-roles.md),
[job-permissions.md](job-permissions.md).

## Where next

- Run it for a team: [deploy.md](deploy.md) (sign-in, SSO, roles, environments), [install.md](install.md)
  (Compose, Kubernetes, runner pools, backups, upgrades).
- Quality and governance: [data-quality.md](data-quality.md), [data-contracts.md](data-contracts.md),
  [governance.md](governance.md), [health.md](health.md).
- Everything else: the [documentation index](index.md).
