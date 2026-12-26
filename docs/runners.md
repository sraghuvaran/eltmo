# Runners, backups and high availability

## How runs execute

Every dbt run goes through the **run queue**, a table in the app database. Runs are taken from
the queue by **runners**:

- Each Eltmo server has an **embedded runner** for the `default` pool. It runs dbt in the
  server process, as before, so a single-server install needs nothing extra.
- A **separate runner** serves other pools. Give an environment a runner pool (Environments >
  Edit > Runner pool, e.g. `prod`) and its jobs wait in the queue until a runner for that pool
  takes them.

A separate runner connects **out** to the app database and nothing connects to it, so it can sit
inside a locked-down production network next to the warehouse, while the web app can't reach
the production warehouse at all.

```bash
ELTMO_DATABASE_URL=postgresql://studio:...@appdb:5432/studio \
ELTMO_SECRET_KEY=... \
ELTMO_DATA_DIR=/data \
python -m app.worker --name prod-runner-1 --pools prod --capacity 4
```

A runner needs:

| | |
| --- | --- |
| The app database | `ELTMO_DATABASE_URL` (PostgreSQL when runners are on other machines) |
| The secret key | the same `ELTMO_SECRET_KEY` as the web app, to read the run's secrets |
| The data folder | the same `ELTMO_DATA_DIR`, as a shared volume (checkouts, profiles, state) |
| dbt | `dbt` on PATH with the adapters the warehouse needs |
| The warehouse | network access to the pool's warehouse |

Runners send a heartbeat every 5 seconds. **Admin > Runners and backups** lists them, how busy
they are and what waits in each pool. A runner that is silent for a minute is lost: its runs are
marked failed (jobs retry them if they have retries). Disable a runner to stop it taking new runs;
remove it once it is offline. Several runners can serve the same pool; each takes the oldest
waiting run.

Settings: `ELTMO_RUNNER_POOLS` (pools of the embedded runner, default `default`; a separate
runner reads it too when `--pools` is not given), `ELTMO_EMBEDDED_RUNNER=off` (a web-only
server), `ELTMO_MAX_CONCURRENT_RUNS` (runs at once per runner, default 4).

Live logs of runs on separate runners stream from the database, about once a second.

A runner that is told to stop (SIGTERM) takes no new runs and waits for the ones it has, up to
`ELTMO_DRAIN_SECONDS` (default 3600), before it exits. On Kubernetes a runner can also start
every run in a pod of its own with CPU and memory limits (`--executor kubernetes`), and runner
pools can scale with their queue: see [kubernetes.md](kubernetes.md).

Run each environment on its own machines, with per-pool keys and enforcement: see
[environment-isolation.md](environment-isolation.md).

## Several app servers

Run two or more Eltmo servers behind a load balancer, with a PostgreSQL app database and a
shared data folder. They elect a **leader** through a lease in the database. The leader runs the
job scheduler, the scheduled backup and the clean-up of lost runs; if it stops, another server
takes over within 30 seconds. A job started on a server keeps running on that server; if that
server stops, the job run is marked failed. Give each server a stable name with
`ELTMO_INSTANCE_NAME` if host names change on restart.

## Where run logs are stored

A run's log text is kept outside the app database (the run row keeps status, times and a pointer), so
long logs don't bloat the database or slow the run and job pages. `ELTMO_LOG_STORE` picks where:

| Value | Where | Notes |
|---|---|---|
| `file` (default) | `ELTMO_LOG_DIR`, or `run-logs/` in the data folder | Append-only file per run. Every app replica and every runner must see the same folder, as they already do for `ELTMO_DATA_DIR` (shared volume or NFS). |
| `s3` | `ELTMO_LOG_S3_BUCKET` / `ELTMO_LOG_S3_PREFIX` (default `run-logs`) | Any S3-compatible store (`ELTMO_LOG_S3_ENDPOINT` for MinIO or R2); needs `pip install boto3`; credentials from the usual `AWS_*` variables. Lines are grouped into one small object per second. No shared disk needed. |
| `db` | the app database | The old behaviour, for tiny installs. |

Runs from before the change keep working: logs still in the database are read as before and a
background task moves finished ones into the log store at startup. Retention rules (logs only, or
whole runs) and deleting a project remove the stored files too. Back up the log folder or bucket if
you need logs for as long as you keep the run history.

## Backups

Eltmo backs up its own database (projects, users, jobs, run history, the audit log):

- **SQLite**: a consistent copy taken while running, gzipped.
- **PostgreSQL**: `pg_dump --format=custom` (install the PostgreSQL client tools on the server),
  or rely on your database service's own snapshots and point-in-time recovery.

Backups go to `ELTMO_BACKUP_DIR` (default `<data dir>/backups`), every night at 03:00 UTC
(`ELTMO_BACKUP_SCHEDULE`, a cron expression, or `off`), keeping the newest 14
(`ELTMO_BACKUP_KEEP`). Take one now from **Admin > Runners and backups** or with
`python -m app.backup create`; download them from that page. Copy them off the server (object
storage, another disk), together with `secret.key` (or `ELTMO_SECRET_KEY`): without the key,
stored secrets in a backup can't be read.

The warehouse data and the git repositories are not part of these backups; the repositories
live on GitHub, and dbt rebuilds the warehouse.

Each backup is checked as soon as it is taken (restored into a scratch copy), recorded with its
sha256, and can be copied off the server with `ELTMO_BACKUP_UPLOAD_COMMAND`. The page and
`/api/metrics` warn when backups are stale or fail their check. See
**[disaster-recovery.md](disaster-recovery.md)** for the full runbook, scenarios and how to
rehearse a restore; the short version follows.

### Restore runbook

1. Stop every Eltmo server and runner.
2. `python -m app.backup list` shows the backups on disk; pick one (or use `latest`), and
   `python -m app.backup verify <file>` checks it first.
3. `python -m app.backup restore <file>` (SQLite: the current database is kept as
   `studio.db.before-restore`; PostgreSQL: runs `pg_restore --clean`).
4. Make sure the same `secret.key` / `ELTMO_SECRET_KEY` is in place.
5. Start the servers, then the runners. Runs that were in progress when the backup was taken are
   marked failed at start-up.

## dbt Fusion (not supported)

dbt Fusion (`dbtf`) support was removed for now so that everything defaults to dbt Core. It was
removed in a single commit, so it can be restored with `git revert`. The code that gates it is
`SUPPORTED_EXECUTABLES` in `backend/app/runner.py`. Projects that were set to Fusion were moved
back to Core on startup.
