# Compliance reports and data retention

Admin only. From the project list: Admin > **Compliance reports** and **Data retention**.

## Reports
Each report is shown in the app and exported as CSV or PDF (the buttons at the top). Every export is written to the audit log with who pulled it and for which period. CSV cells that start with `=`, `+`, `-` or `@` are prefixed with a quote so a spreadsheet cannot run them as formulas.

| Report | What it answers | Period |
|---|---|---|
| Access review | Every account: role, who set it (manual or SSO), project/environment access (direct and via teams), teams, API tokens, last sign-in. Accounts that never signed in, or not for 90 days, are flagged. | now |
| Permission changes | Who gave or removed access, with the account and the role: users, teams, project roles, SSO mapping, tokens, limits, what each steward looks after, and who sees which pages, reports and unmasked values. | yes |
| Change history | Everything changed through Eltmo, with result (allowed or refused). | yes |
| Production changes | Production deployments (commit, approvers), job runs, edits to Production's environment and connections. | yes |
| Data access | Every time data was read: SQL page, Explore, reports, metrics and semantic layer, data previews, Develop, ingestion test loads and failing rows. Who, where, environment, query, rows, masked columns. Previews and test loads are recorded from 0.5.0 on. | yes |
| Sign-ins | Successful and failed sign-ins. | yes |
| Sensitive data inventory | Every sensitive column (dbt `meta.sensitivity` tags and columns inheriting it through column lineage), whether masked, owner and team. Read from the Production checkout when it has a manifest, else the main checkout. | now |

API: `GET /api/compliance/reports`, `GET /api/compliance/reports/{id}?since=YYYY-MM-DD&until=YYYY-MM-DD&format=json|csv|pdf`. The PDF is built without extra libraries (built-in Helvetica, landscape A4; non-Latin characters show as `?`). Reports hold at most 20,000 rows; narrow the period for more.

Code: `backend/app/compliance.py`.

## Retention
Two kinds, both off until set. Purges run once a day on the leader replica (`worker.maintenance`), and can be run by hand.

**Eltmo records** (0 = keep forever): audit log (at least 30 days), dbt runs, dbt run logs only (log text emptied, run kept), job runs, pull request checks, alert events, quality/health snapshots, deployment records. Expired sign-in sessions are always removed. Backups keep their own schedule.

**Warehouse table rules**: "delete rows from `schema.table` where `column` is older than N days", in one environment's database. The column must be a date or timestamp. Use it for tables Eltmo does not rebuild, such as raw tables loaded by dlt; dbt models are rebuilt in full. Each rule has a **safety limit** (default 50%): an automatic run that would delete more than that share of the table is skipped with a message, and an admin must run it by hand after checking. Names are validated as plain identifiers and quoted. Rows deleted is the count taken just before the delete.

**Legal hold**: with a reason; while on, no purge runs, scheduled or manual.

Every purge, and every rule change, is written to the audit log and to a short history on the page.

API: `GET/PUT /api/retention`, `POST /api/retention/preview`, `POST /api/retention/run`, `POST/PUT/DELETE /api/retention/rules[/{id}]`, `POST /api/retention/rules/{id}/preview|run`. Settings live in the `settings` table (`retention:app`, `retention:tables`, `retention:history`, `retention:last_run`). Code: `backend/app/retention.py`. Tests: `backend/tests/test_compliance.py`.
