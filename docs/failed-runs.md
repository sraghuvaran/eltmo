# Failed runs

When a run fails, Eltmo shows what broke instead of leaving you to read the log.

- **Run page:** a red box at the top names the failing models and tests (linked to the catalog), the first error from the dbt log, and a plain-language likely cause (credentials, connection, missing upstream table, compile error, timeout and so on). If dbt stopped before running any node, such as a bad profile, the box says so.
- **Retry failed and skipped:** starts a new run that selects only the models that failed plus the ones skipped because of them (`dbt build --select a b c`). Available for runs started from Develop. A run from a job is retried from the job.
- **Job run page:** each failed step carries the same box. **Resume from failure** starts a new run of the job that skips the steps that already passed and retries only the failing and skipped models in the failed step. It goes through approvals like any other run of that job.
- **Alerts:** a failed job's error, and so the Slack, Teams, email and paging messages, now names the failing models (for example `Step 'build' failed. 1 failed: orders (model); 4 skipped because of it`).

Code: `backend/app/failures.py`, `POST /api/projects/{id}/runs/{run}/rerun`, `POST /api/job-runs/{id}/rerun`.
