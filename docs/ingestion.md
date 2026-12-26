# Ingestion with dlt

Eltmo runs [dlt](https://dlthub.com/docs) (data load tool) pipelines to load raw data, so a
team can build ingestion and transformation in one repo, one review flow and one job.

## Where pipelines live

A pipeline is a Python file in the `ingest/` folder of the dbt project (next to
`dbt_project.yml`) that builds a dlt pipeline **without naming a destination**:

```python
"""GitHub API.

Issues and pull requests of our repos.
"""
import dlt
from dlt.sources.rest_api import rest_api_source

source = rest_api_source({...})

if __name__ == "__main__":
    pipeline = dlt.pipeline(pipeline_name="github", dataset_name="raw_github")
    print(pipeline.run(source))
```

- The file name is the pipeline's name in Eltmo (`ingest/github.py` is `github`). Files that
  start with `_` are helpers you can import, not pipelines.
- `dataset_name` is the schema the tables land in. Keep it the same everywhere: each
  environment has its own database, so dev, staging and production never mix.
- The first line of the docstring is the source's label in lineage.

Create one from **Ingestion > New pipeline** (templates: REST API, SQL database, Python), or
add the file in the IDE. New files are in your workspace: commit and push them from **Git**.

## Where it loads

Eltmo runs the file with `python -u` (the server's Python, or `ELTMO_DLT_PYTHON`), in the
`ingest/` folder, and points dlt at the warehouse of the dbt target the run uses:

| Where it runs | Loads into |
| --- | --- |
| Ingestion page or IDE (**Run**) | your development connection (with your own credentials if you set them) |
| A job with an environment | that environment's connection (its branch's code, its database) |
| A job without an environment | the job's target, or the project's default |

It sets dlt's standard variables (`DESTINATION_TYPE`, `DESTINATION__<TYPE>__CREDENTIALS`) for
PostgreSQL, DuckDB (and MotherDuck), Redshift (user and password; not IAM) and BigQuery (service
account, key file, or application default credentials). Secrets are passed only as environment
variables.

**Source secrets** (API tokens, database URLs) go in the environment's variables and secrets,
named the dlt way, for example `SOURCES__GITHUB__TOKEN`, read in the file with
`dlt.secrets["sources.github.token"]`. For local runs you can use `ingest/.dlt/secrets.toml`,
which the generated `.gitignore` keeps out of git.

dlt's own state (incremental cursors, schemas) is kept per workspace and per environment in the
Eltmo data folder, and dlt also stores it in the destination, so a fresh server picks up where
the last load stopped.

## In jobs

In a job, add a step **dlt pipeline (load)** and pick the pipeline. Put it before the dbt steps:

```
dlt github  →  deps  →  build  →  source freshness
```

A failed load stops the job before dbt runs, with the usual retries, time limit and alerts.

Each step has two flow options:

- **If this step fails: keep going.** The job carries on with the next step and finishes as
  success, with a note naming the steps that failed (use it for a flaky, non-critical source).
  The default is **stop the job**.
- **Run at the same time as the step above** (dlt steps right after a dlt step). Several
  pipelines load together, then the next dbt step waits for all of them. dbt steps always run one
  at a time because they share the project's `target/` folder.

Every step is its own run with its own log, shown on the job run page. "Resume from failure" is
not offered for jobs that use keep-going or parallel steps.
Airflow export turns the step into a `BashOperator` that runs the same file; set the
destination variables on the Airflow workers and install the pipeline's requirements there (the
per-pipeline environments are an Eltmo runner feature).

## Lineage and dbt sources

After a pipeline has run, Eltmo reads the tables it loaded from dlt's schema and:

- shows **API → pipeline → raw tables → models** in Lineage. A dbt source is linked when its
  schema is the pipeline's dataset; loaded tables no dbt source reads yet show as dashed
  *raw table* nodes.
- offers **Generate dbt sources** on the Ingestion page: it writes
  `models/staging/<pipeline>/_<pipeline>__sources.yml` with every table and column, and
  optionally one `stg_<pipeline>__<table>.sql` per table. Existing files are never overwritten.

## Complex pipelines

**Shared code.** Put helpers in `ingest/` files starting with `_` (`_common.py`) or in
sub-folders (`ingest/lib/`) and import them. `ingest/` and the project root are on `PYTHONPATH`,
so `from _common import auth` and `from ingest.lib import paging` both work. Files starting with
`_` are never listed as pipelines.

**Python packages per pipeline.** Add `ingest/<name>.requirements.txt` (for one pipeline) or
`ingest/requirements.txt` (for all of them). The first run builds a virtual environment for that
exact list, on whichever runner picks the run up, and later runs reuse it. It can see the
runner's own packages (dlt), so you list only what is extra, and two pipelines can pin different
versions of the same library. A failed install fails the run with pip's output in the log.
To use a private index, set `PIP_INDEX_URL` (or `PIP_EXTRA_INDEX_URL`) in the environment's
variables and secrets.

**Central packages per environment.** Under **Environments > (environment) > Python packages for
ingestion**, an admin sets one list (`requests==2.32.3`, `pandas>=2.2`) for the whole environment.
Every dlt pipeline that runs there, in jobs or from the IDE, uses it, and a pipeline's own
`requirements.txt` is added on top. The same list gives the same shared environment, so it is
installed once per runner, not once per pipeline. **Install now** prepares it ahead of time on the
runner pool the environment uses (a run named `dlt packages <environment>`); otherwise the first
pipeline run installs it. Each environment has its own list, so production can stay on pinned
versions while development tries new ones. Only package names with optional versions are accepted
here (no URLs or flags); use `PIP_INDEX_URL` in the environment's variables for a private index.
On Kubernetes pods the install happens in the pod, so put packages every run needs in your image
(`ELTMO_DLT_PYTHON`) if start-up time matters.

The first pipeline you create also writes `ingest/README.md` (the folder explained for your team) and a commented `ingest/pipelines.yml`. dbt ignores the whole folder.

**Time and memory limits.** `ingest/pipelines.yml`:

```yaml
github:
  timeout_minutes: 90      # the run is stopped after this long (the project limit still applies)
  memory_mb: 4096          # address-space limit for the pipeline's process (Linux)
  requirements: reqs/gh.txt   # optional; default is the files above
```

For a job step the job's own timeout and retries apply on top. On Kubernetes, size the pod with
the runner pool's resources (see the Helm chart notes); `memory_mb` makes Python fail with
`MemoryError` instead of the pod being killed.

**Secrets and config.** Keys the file reads by literal name (`dlt.secrets["sources.github.token"]`,
`dlt.secrets.get(...)`, `dlt.config[...]`) are listed on the pipeline card, with a warning for any
that is not set in the environment as `SOURCES__GITHUB__TOKEN`.

**Logs.** Output streams live to the run page and is kept with the run; secret values are masked.
Use `progress="log"` in `dlt.pipeline(...)` for per-step progress in long loads.

**Incremental state.** The card shows where each incremental resource continues from
(`resource.cursor continues from <value>`), read from dlt's pipeline state. To re-load from the
start, run `dlt pipeline <pipeline_name> drop` (or use `refresh="drop_sources"` once) with the
destination variables set; dlt also keeps state in the destination, so deleting local files alone
does not reset it.

**Testing.** **Test** on a pipeline card (or `POST .../ingest/<name>/test`) runs it into a
throwaway DuckDB file in the data folder, so the warehouse is untouched, with
`ELTMO_TEST_MODE=1` set. Use it to load a sample:

```python
source = my_source()
if os.environ.get("ELTMO_TEST_MODE") == "1":
    source = source.add_limit(5)   # five pages instead of the full history
```

## Column lineage

Column lineage covers ingestion: a dlt column feeds the dbt source column of the same name, which
feeds the model columns that select it. Pick any model column in Lineage > Columns and follow it
back to the table dlt loaded (shown as a *raw table* node that opens Ingestion). If a dbt source
declares no columns, Eltmo uses the columns dlt loaded, so models that select from it still
trace. Column lineage appears after the pipeline has run once, because the columns come from dlt's
schema. dlt flattens nested JSON into columns such as `address__city` and into child tables;
child tables are not linked.

## Installing dlt

`backend/requirements.txt` (and so the Docker image) installs dlt, which already loads into
PostgreSQL and DuckDB. For Redshift or BigQuery install `dlt[redshift]` or `dlt[bigquery]`, plus
whatever your sources need (for example `sqlalchemy` and a driver for `sql_database`).

## Try it

`examples/retail_demo/ingest/store_weather.py` loads daily weather for each store city from the
free Open-Meteo API, incrementally, into `raw_weather.daily_weather`, which the demo declares as
the dbt source `weather`. Run it from **Ingestion**, then open Lineage.

## Editing pipelines in the IDE

Open a Python file in **Develop** and the editor switches to Python: the toolbar, the bottom panels
and the shortcuts change, while SQL and YAML files keep the dbt experience.

| Where | What |
| --- | --- |
| Toolbar | **Format** (Ruff: import order and layout), **Check**, a resource picker, **Test**, **Install deps**, **Run pipeline** |
| Console | The run's log, streamed live, and this pipeline's recent runs (run, test, install) |
| Loaded data | After **Test**: the tables, nested tables, columns (with dlt's types and keys) and rows that were loaded, from the throwaway DuckDB file |
| Problems | Syntax errors as you type, [Ruff](https://docs.astral.sh/ruff/) findings, and Eltmo's pipeline checks (below) |
| Secrets & state | Every `dlt.secrets` / `dlt.config` key the file reads, or takes as `dlt.secrets.value` argument, with whether this environment has it; **Set for me** stores it as your own encrypted variable; the incremental cursors, with **Reset and reload** per resource |
| Requirements | The pipeline's requirements file (created if missing), line checks, and whether its environment is built |

**Test** loads a sample into a throwaway DuckDB file, so your warehouse is not touched. **Run pipeline**
loads into your development database. Pick one resource in the toolbar to load only that resource
(`with_resources`); the test's page limit stops each resource after that many pages of items. **Reset and
reload** runs with dlt's `refresh="drop_resources"`: it drops that resource's tables and incremental state in
your development database and loads it again, and is recorded in the audit log.

Pipeline checks: `DK101` the file builds no pipeline, `DK102` `destination=` is set in code,
`DK103` no `dataset_name`, `DK104` no `pipeline_name`, `DK105` nothing calls `.run()`, `DK106` a secret read
from `dlt.config`, `DK107` an import nothing provides (not installed, not in the requirements). Ruff uses
the project's `ruff.toml` or `[tool.ruff]` if there is one; otherwise Eltmo's defaults (Ruff's defaults
plus whitespace and import order, 120 columns).

Autocomplete reads the Python that runs the pipeline: after `import` or `from x import`, and after `dlt.`,
`dlt.sources.rest_api.`, `pipeline.` or any installed package, it lists real names with signatures. When the
pipeline has requirements, it asks that pipeline's own environment once it is built.

Requirements files in `ingest/` (`.txt`) and `ruff.toml` / `pyproject.toml` are now editable in the IDE.

## Missing Python packages

dlt imports some packages for you, so your script never names them: the `sql_database` source needs SQLAlchemy and a
database driver (`psycopg2-binary` for Postgres, `pymysql`, `pymssql`, `oracledb`). Eltmo handles this in three places:

- **While you type**, Problems flags them (DK108) with a one-click *Add to requirements and install*. A **Fix N missing packages**
  button appears in the toolbar. Direct imports that nothing provides (DK107) get the same treatment.
- **When a run fails** on `ModuleNotFoundError`, the console says which module and offers *Add <module> and install*. After the
  install succeeds, Eltmo repeats the run that failed.
- **In job and run summaries**, the failure is classified as a missing package, with the pip name (`yaml` is `pyyaml`).

SQLAlchemy ships with the Eltmo image, so `sql_database` works out of the box with the server's Postgres driver; other
drivers go in the pipeline's requirements file. The requirements file is part of the branch, so packages promote with the code.

## Sync health

**Ingestion > Sync health** shows, for each pipeline, whether it is `healthy`, `stale` (no successful
load within its limit), `failing` (the last load failed) or never loaded. Open a row for:

- **Tables**: when each table last got rows, rows in the last load and over the runs kept.
- **Schema changes**: new tables or columns, removed columns, changed types, found by comparing the
  schema after each successful load with the one before.
- **Rows per run**: a bar per run (red for failed runs).

The numbers come from a `[eltmo-sync]` line the dlt shim prints after each load, so they work on any
runner and appear in the run log. Loads that happened before this feature have no row counts.

The limit is `freshness_minutes` per pipeline in `ingest/pipelines.yml` (default 1440, 24 hours).
Channels on the Alerts page can subscribe to `sync_stale`, `sync_failed` and `sync_schema_changed`.
The worker checks every few minutes, sends each alert once, and sends a resolve when the pipeline syncs
again. The first check after an upgrade does not alert on schema changes already in the history.
