# Run dbt (Develop)

There is **one** way to run dbt in Develop: the **Run dbt** tab in the bottom panel. Scheduled and approved runs stay under Jobs.

1. Pick a **command** (build, run, test, seed, snapshot, compile, deps, docs generate, source freshness, ls, retry, parse, debug).
2. Pick **Run on**: the whole project, the open model, it with everything upstream and/or downstream, a model you choose, or any selector such as `tag:daily` or `path:models/staging`. It follows the file you have open.
3. Optionally tick full refresh or stop at first failure, or open **More options** for other dbt options such as `--vars '{"load_source_data": true}'`, `--target dev` or `--threads 4`.
4. Press **Run**. The exact command is shown under the form before you run it. Output streams in with the failure summary; the panel also polls the run's status, so a lost stream message (sleeping phone, proxy) cannot leave it on "running". **Cancel** stops it.

**History** lists every command run in your workspace (run number, exact command, status, duration, start time, branch), read from the server so it is the same on any device and after a reload. Click a row to reopen its full log and failure summary, or press **Run again**. Scheduled job runs are not listed there.

The **Run** button in the editor toolbar sends `run --select <open model>` to this panel (and runs it).

Right-click a model, seed, snapshot or folder in the file tree to run it from there; it goes through the same panel.

Safety: everything goes to `POST /api/projects/{id}/runs/command` (`backend/app/dbtcmd.py`), which never uses a shell, accepts only dbt subcommands and an allow-list of flags (no `--project-dir`, `--profiles-dir`, ...), and refuses other programs, installs, pipes, redirects, `&&` and `;`. It runs in the caller's workspace and dev target, needs the developer role, and goes through the same limits, target check and secret scrubbing as every run. `dbt deps` is allowed (installs dbt packages). Typed options run exactly as written (no automatic `docs generate`).

## Running against Staging or Production

The branch checked out in Develop decides where a command runs. On a feature branch, or any branch that is not an
environment's, it runs on Development. On the branch of a Staging, QA or Production environment (for example
`stage`), it runs against **that environment's connection**, with the code of that branch, if the environment's
**Run from Develop** setting (Environments > edit) lets this person:

| Setting | Who may | Default for |
| --- | --- | --- |
| Off | nobody; only that environment's jobs change it | Production |
| Admins | admins | Staging, QA and other pre-production environments |
| Developers | developers and admins | (a team's choice) |

Where the setting does not allow it, the run goes to Development and the panel says why. The panel shows in plain
text where the next run will go (`GET /runs/destination`); there is no environment picker, so code and database can
not be mismatched. A hand-typed `--target` may only name the connection the branch already selects (otherwise 403).

Safeguards, enforced on the server (`_run_project` in `backend/app/main.py`, `run_view` in
`backend/app/environments.py`): a run only ever carries its own environment's connection and secrets; extra
environment variables are refused on such runs (they could repoint a connection); and the run is refused if the
connection writes to the same database as another environment. Every run against another environment is written to
the audit log (method `RUN`) with who ran what, the environment and the branch. Runs stay in the person's own
workspace and History.

**Personal logins.** Under Environments > "Your logins for other environments" a developer can enter their own
warehouse user, password or schema for an environment they may run against (like dbt Cloud personal credentials).
Their runs there then use that login, so the warehouse's own grants decide what they can change. Passwords are
encrypted and passed to dbt as environment variables, never written to disk.
