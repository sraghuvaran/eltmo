# Disaster recovery

What Eltmo keeps, how often, and how to get back after losing a server, a database or a
disk. Everything here can be rehearsed: `python -m app.backup verify` checks the newest backup
(a PostgreSQL backup is test-restored when `ELTMO_BACKUP_VERIFY_URL` is set), so a bad backup is found the day it is taken, not the day you
need it. The backups taken before an upgrade ([install.md, section 13](install.md#the-upgrade-button)) also include every file in the data folder.

## What is protected

| What | Where it lives | Protected by |
| --- | --- | --- |
| Projects, users, roles, teams, jobs, run history, audit log, alerts, contracts, glossary | the app database (SQLite file or PostgreSQL) | **app backups** below, or your managed database's own snapshots |
| Stored secrets (connections, tokens) | in the database, encrypted | the backup, **plus** `ELTMO_SECRET_KEY` kept elsewhere |
| dbt code | your git repositories | GitHub |
| Developers' uncommitted edits | their working folders under `<data dir>/workspaces` | optional **files backup** (`ELTMO_BACKUP_INCLUDE_WORKSPACES=true`) |
| Warehouse data | your warehouse | not Eltmo: rebuild with dbt, or use the warehouse's own backups |

**Recovery point (RPO)** is the age of the newest backup: 24 hours with the default nightly
schedule. Lower it by changing `ELTMO_BACKUP_SCHEDULE` (for example `0 */4 * * *`), or on
PostgreSQL by using point-in-time recovery from your database service. **Recovery time (RTO)**
is how long a restore plus a restart takes: the restore itself is seconds to minutes (a
restore of an empty install took under a second on PostgreSQL), and then you start the servers.

## Settings

| Variable | Default | What it does |
| --- | --- | --- |
| `ELTMO_BACKUP_SCHEDULE` | `0 3 * * *` | cron, UTC; `off` to stop |
| `ELTMO_BACKUP_KEEP` | `14` | newest backups kept (database and files archives each) |
| `ELTMO_BACKUP_DIR` | `<data dir>/backups` | where they go |
| `ELTMO_BACKUP_UPLOAD_COMMAND` | none | copies each backup off the server, e.g. `aws s3 cp {file} s3://my-bucket/eltmo/{name}` (`{file}` is the path, `{name}` the file name). Run without a shell, so quote nothing you do not need to. |
| `ELTMO_BACKUP_VERIFY_URL` | none | PostgreSQL only: a **scratch** database each backup is restored into as a test. It is wiped every time, and Eltmo refuses to use the live database here. |
| `ELTMO_BACKUP_INCLUDE_WORKSPACES` | `false` | also archive developers' working folders (without `target`, `dbt_packages`, `logs` and DuckDB files) |
| `ELTMO_BACKUP_MAX_AGE_HOURS` | `26` | the backup page and `/api/metrics` call the plan unhealthy past this |
| `ELTMO_SECRET_KEY` | generated file | **set it** and keep a copy in your secret manager |

Each backup is checked right after it is taken: SQLite backups are unpacked into a scratch file
and run through SQLite's integrity check, with the core tables and row counts looked at;
PostgreSQL archives are read, and restored into `ELTMO_BACKUP_VERIFY_URL` when that is set.
The result, the file's sha256 and whether the upload worked are shown on **Admin → Runners and
backups**, where **Check now** re-runs the check. A restore refuses a backup that fails its check.

Watch it: `eltmo_backup_healthy` (1 or 0) and `eltmo_backup_age_hours` are in
`/api/metrics`, so an alert on `eltmo_backup_healthy == 0` for an hour tells you before you need a
backup that is not there. `python -m app.backup status` prints the same and exits 1 when unhealthy
(handy for a Kubernetes liveness-style check or a cron job).

## Runbook: restore the app database

Use this when the database is lost or damaged, or after a bad change you want to undo.

1. **Decide the backup.** `python -m app.backup list` shows the files in the backup folder, newest
   first (it reads the disk, so it works when the database itself is gone). If the server's disk is
   gone too, fetch the file from your off-site copy into an empty folder and set
   `ELTMO_BACKUP_DIR` to it.
2. **Stop every app server and runner.** Docker Compose: `docker compose stop eltmo runner`.
   Kubernetes: scale the app Deployment and the runner Deployments to 0.
3. **Check it.** `python -m app.backup verify <file>` (leave `<file>` out for the newest).
4. **Put the secret key back.** The same `ELTMO_SECRET_KEY` (or `secret.key`) the backup was
   taken under. Without it the database restores but stored secrets cannot be read; people re-enter
   connection passwords.
5. **Restore.** `python -m app.backup restore <file>` (or `restore latest`).
   - SQLite: the current file is kept next to it as `studio.db.before-restore`.
   - PostgreSQL: `pg_restore --clean --if-exists` into `ELTMO_DATABASE_URL`. The database
     must exist. The client tools must be at least the server's version: a newer `pg_dump` than the
     server will not restore on an older one.
   - Working folders: `python -m app.backup restore <eltmo-files-...tar.gz>` puts back
     `workspaces/` and keeps the old folder as `workspaces.before-restore`.
   With everything stopped, run it in a one-off container: `docker compose run --rm eltmo python -m app.backup restore latest`.
6. **Start the app servers, then the runners.** Runs that were in progress are marked failed at
   start-up; scheduled jobs pick up at their next time.
7. **Check.** Sign in, open Runners and backups, and run **Check now** on the restored backup's row.
   Trigger one job. Review the audit log for what happened between the backup and the incident:
   changes after it are lost and may need redoing.

## Scenarios

- **Database corrupted or dropped.** Runbook above.
- **Server or node lost, database service fine.** Start a new Eltmo pointed at the same
  `ELTMO_DATABASE_URL` and the same `ELTMO_SECRET_KEY`. Nothing to restore; workspaces are
  re-cloned when people next open them (uncommitted edits on the lost disk are gone unless you take
  files backups).
- **Whole region or account lost.** Create the database, restore the newest off-site backup into it
  (runbook, from step 1), install Eltmo with the same secret key, set `ELTMO_PUBLIC_URL` to the
  new address, and update the OAuth and GitHub webhook callback URLs.
- **Secret key lost.** Backups still restore, but encrypted values (saved connection passwords,
  GitHub tokens) read as missing. Set a new `ELTMO_SECRET_KEY` and re-enter them; people sign in with
  GitHub again. This is why the key is stored apart from the backups.
- **A bad deploy.** Roll the image back first (a Helm rollback, or the previous image tag); Eltmo
  only adds columns on upgrade, so the older version keeps working. Restore only if data was damaged.
- **Someone deleted a project or job.** Restore into a scratch install (a fresh data folder), copy
  what you need back by hand, or accept the loss of changes since the backup.

## Rehearse it

Do this after setting up backups and after each upgrade, and put the date in your runbook:

1. `python -m app.backup create` then `python -m app.backup verify`. It should print `OK` with row counts.
2. On a scratch install (own data folder or database), `python -m app.backup restore <file>` and sign in.
3. Time steps 1 to 2: that is your real recovery time.
4. Tamper with a copy of a backup (cut it in half) and confirm `verify` says `FAIL` and `restore`
   refuses it.

The test suite does steps 1 to 4 for SQLite on every run (`backend/tests/test_ops.py`). On
2026-12-10 the same drill was run against PostgreSQL 16: back up, drop the whole schema,
`restore latest`, sign in as the restored admin; the restore took 0.8 seconds.
