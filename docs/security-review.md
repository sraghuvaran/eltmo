# Security review

Eltmo was reviewed on December 10 2026, before its first numbered release (backend, frontend, Dockerfile, Helm chart), and again before
0.3.1. This page lists what was found, what was fixed and what is still open, so you can judge the risk for your own
install. Tests are in `backend/tests/test_security.py`; file and line numbers are those of the reviewed version.
It was done by the project itself. No outside company has audited Eltmo. To report a problem: [SECURITY.md](../SECURITY.md).

**Still open**

- A developer can run code on the server or its runners (D1 below). Use separate runners for Production if that matters to you.
- Helm: the app pod has no read-only root filesystem and no NetworkPolicy of its own (runner pools have an optional one).
- GitHub sign-in asks for the wide `repo` permission. The GitHub App and deploy keys need much less
  ([git-workflow.md](git-workflow.md)).

## Critical / High

| # | Finding | Where | Status |
|---|---------|-------|--------|
| H1 | **Account takeover through SSO email matching.** A sign-in found the user by `provider+subject` *or by email*, then rebound that account to the new identity. Anyone whose identity provider returns an unverified or unstated email (OIDC with no `email_verified` claim was accepted) could sign in as a local admin with that email. | `auth.py:548` (`store.find_user(..., email=)`), `auth.py:~505` (`email_verified is False` only), `store.py:893` | Fixed: match on subject only; an email may claim only an account an admin pre-created that has no password and no sign-in yet; OIDC needs `email_verified: true`; GitHub uses only its verified primary email. |
| H2 | **Environment boundary bypass.** `target` in run, IDE compile/preview and contract-generate requests was passed straight to dbt. A developer in their Development workspace could run `dbt build --target prod` with production's credentials, skipping job approvals and per-environment roles. | `main.py:2227` (+ IDE compile/preview, contracts/generate) | Fixed: `_check_target` refuses the connection of a staging/production environment unless the caller administers it. |
| H3 | **The SQL page is not read-only or sandboxed.** (a) DuckDB: `select * from read_text('/proc/self/environ')` / `read_csv(...)` / `glob()` read any file the server can, including `secret.key`, the SQLite app DB and every env var, which gives full takeover. (b) Templates: `{{ run_query('drop ...') }}`, `{{ env_var('ELTMO_...') }}` are executed by `dbt compile` with the warehouse's write credentials before the read-only check sees the result. | `warehouses/duck.py:36`, `sqlquery.py:122` | Fixed: `harden()` for DuckDB (`enable_external_access=false`, `lock_configuration`; MotherDuck closes the local disk instead); templates calling `run_query`, `statement`, `env_var`, `adapter`, `modules`, `do`... are refused. Residual: a project macro written by a developer can still call `run_query` (see D1). |
| H4 | **dbt subprocesses inherit the server's environment.** Macros, `env_var()` in inline SQL and profiles can read it. Only five names were removed, so `ELTMO_METRICS_TOKEN`, `ELTMO_SMTP_PASSWORD`, the Vault ids, `DATABASE_URL` (Railway/Heroku style) and the backup hooks leaked to anyone who can run dbt. | `runner.py:125-137` | Fixed: wider deny-list (`runner.APP_SECRETS`). Warehouse variables like `PGPASSWORD` still pass on purpose (documented in the connection form). |
| H5 | **Option injection into dbt.** `--select`/`--exclude` text is split on spaces and passed as argv, so `a --project-dir /data/repos/other-project` made dbt run another project's code, or `--log-path`/`--target-path` wrote elsewhere. | `runner.py:97-101`, regex at `runner.py:48` | Fixed: a word may not start with `-`. |
| H6 | **PII masking is easy to bypass.** Only a bare column, `CAST` or `COALESCE` was masked: `lower(email)`, `email \|\| ''`, `md5(email)`, `left(email, 50)` came back in clear text. | `governance.py:446` | Fixed: any expression built from a sensitive column is masked (counts are not). Still not covered: profiling top values/min/max, metric dimension values, failing rows, and queries that do not parse (fail open). Treat masking as a convenience, not a boundary, until those are closed. |
| H7 | **Viewer-reachable template injection (likely).** `POST .../metrics/query` and `sl/sql` are open to viewers; filter values reach MetricFlow's `--where`, which is rendered as a Jinja template, so `'{{ ... }}'` inside a value is evaluated. Whether MetricFlow's environment is sandboxed was not verified here, so this is rated by worst case. | `metrics.py:119` | Fixed: values containing `{{`, `{%`, `{#` are refused. |
| H8 | **The container could stay root** on platforms that mount the data volume as root. | `backend/entrypoint.sh` | Fixed: it starts as root only to correct the ownership of the volume, then drops to uid 10001. |

## Medium

- **M1 First visitor becomes admin.** `/api/auth/setup` was open while there were no users, and the first OAuth sign-in also became admin (`auth.py:526`). Fixed, see the follow-up.
- **M2 `ELTMO_SECRET_KEY` not set:** the key is then made in the data folder, next to the backups, so a stolen copy of that folder decrypts every stored secret. Always set the variable.
- **M3 Sign-in throttle trusts a spoofable address.** Dockerfile `--forwarded-allow-ips "*"` plus a per-IP key let a script rotate `X-Forwarded-For` and guess passwords without limit. Fixed: also 20 failures per name from anywhere. Restrict `--forwarded-allow-ips` to your proxy where you can.
- **M4 SSRF from admin-configured URLs** (alert webhooks, BI connections, job webhooks) with no address checks, redirects followed, and the first 300 bytes of the response shown in the error. A project admin could probe internal https services and cloud metadata. Fixed with `netguard.py`: link-local/metadata always refused, private/loopback refused for webhooks unless `ELTMO_ALLOW_PRIVATE_URLS=true` (BI tools may be internal), no redirects, no response body in errors. DNS rebinding between check and connect is not handled.
- **M5 API tokens could set a password** for an SSO user (`/api/me/password`), a persistent foothold from a leaked low-scope token; password changes did not end other sessions. Fixed.
- **M6 No security headers** (framing, sniffing). Added `X-Frame-Options`, `nosniff`, a `frame-ancestors` CSP, `Referrer-Policy`. A full script CSP was not added: it needs testing against the built frontend. HSTS belongs on the proxy.
- **M7 Open GitHub sign-in.** With `ELTMO_GITHUB_CLIENT_ID` set and no `ELTMO_GITHUB_ORG`, any GitHub user can sign in as a viewer (`ELTMO_ALLOW_SIGNUP` defaults to true). Set the org or turn signup off. The OAuth scope also asks for full `repo` access (needed for push; a fine-grained flow would be tighter).

## Design risks (not fixable with a patch)

- **D1 Developer = code execution on the server.** Developers can edit macros, `dbt_project.yml`, `profiles.yml`, packages and Python models, and dbt/DuckDB plugins load code. Anyone with the developer role should be trusted like a shell user of the app container. Mitigations: run jobs and workspaces on isolated runners (the Kubernetes executor exists), non-root, read-only root filesystem, network policy, and a separate app DB host that the runner pods cannot reach.
- **D2 Backups hold the app database** (users, session hashes, encrypted secrets, audit log). Admin-only download is correct; keep `ELTMO_BACKUP_UPLOAD_COMMAND` targets private and encrypt them.

## Low / hardening

- Helm: no `readOnlyRootFilesystem`, no `seccompProfile: RuntimeDefault`, no NetworkPolicy (`deploy/helm/eltmo/values.yaml:115-126`). docker-compose falls back to passwords `studio`/`dbt` when `.env` omits them.
- `/api/git/remote-branches` lets any developer make the server contact any https git host (low SSRF).
- Session cookies are not rotated at sign-in; roles are read live, so demotion works at once.
- `BI`/dashboard links from external tools are rendered as `href` without a scheme check (`Lineage.tsx:241`, `Dashboards.tsx:221`); a `javascript:` URL from a compromised BI tool would run on click.
- Python dependency scan: only transitive `orjson` 3.13.0 advisories (denial of service); npm audit (runtime deps): 0 findings.

## What was checked and held up

Passwords (scrypt, constant-time compare), session and API-token storage (only SHA-256 hashes), role checks on every route (the `authorize` dependency covers all `/api/*` routes; project scope is resolved from `project_id`, `job_id`, `run_id` and friends; consumer, grant and channel ids are checked against their project), CSRF (custom header required for cookie sessions, SameSite=Lax), webhook signature (HMAC, constant time, fails closed), file API path traversal (`files.safe_path` resolves and bounds), git argument handling (`--`, branch-name check, token scoped to github.com only and scrubbed from errors), profile secrets masked in the API, WHERE values in profiling and metrics quoted, SSE streams, non-root image, Helm pod security basics.

## Follow-up (Dec 15 2026)

- Fixed: external links from BI tools, pull requests and CI no longer render `javascript:` URLs (`frontend/src/components/safeUrl.ts`); `/api/git/remote-branches` refuses link-local/metadata addresses; the Helm pod runs with the `RuntimeDefault` seccomp profile.
- Checked, not a finding: a session token is created server-side at each sign-in (no pre-login session exists to fix), so cookie rotation is not needed.
- Dec 15 pass 2: the compose file no longer falls back to default database passwords (it refuses to start until `APP_DB_PASSWORD` and `WAREHOUSE_PASSWORD` are set; `.env.example` has `change-me-*` placeholders). A script CSP (`script-src 'self'`, no inline scripts) is sent in report-only mode by default: browsers log violations in the console and nothing breaks. Set `ELTMO_CSP=enforce` once the console is clean, `off` to drop it. Runner pools already have an opt-in NetworkPolicy (`runners.pools[].networkPolicy`).

## Follow-up (Dec 19 2026, release 0.3.1)

- **M1 closed by default.** The setup page and the first OAuth sign-in only create an admin when the app is opened on localhost (`ELTMO_PUBLIC_URL` and the `Host` header both local). On a public address, set `ELTMO_ADMIN_USER`/`_PASSWORD` or `ELTMO_ADMIN_EMAILS`; `ELTMO_ALLOW_OPEN_SETUP=true` opts back in. `/api/auth/me` reports `setup_blocked` and the sign-in page says what to set.
- **M7 closed by default.** `ELTMO_ALLOW_SIGNUP` unset now means: GitHub sign-in creates accounts only with `ELTMO_GITHUB_ORG` set; OIDC keeps trusting the provider (plus `ELTMO_OIDC_ALLOWED_DOMAINS` and SSO group rules). `true` or `false` always wins. The OAuth `repo` scope is unchanged (GitHub App sign-in is still open).
- **M3 tightened.** The image no longer passes `--forwarded-allow-ips "*"`. The entrypoint sets `FORWARDED_ALLOW_IPS` to loopback and private ranges (including 100.64.0.0/10 and fc00::/7) unless you set it; `*` is opt-in.
- **M6 closed.** The script CSP is enforced by default (`ELTMO_CSP=report|off` to change).
- **M4 closed.** `netguard.urlopen` resolves the name once, checks every address and connects to the checked address (TLS still verifies the certificate against the name), so DNS rebinding cannot swap in a private address. Through an outbound HTTP proxy only the earlier name check applies, because the proxy does the lookup.
- **D2 warning.** The Runners page and `/api/backups` warn when `ELTMO_BACKUP_UPLOAD_COMMAND` is not set (backups stay on the server's disk). It does not turn the plan "unhealthy", so alerts stay quiet.

## Follow-up (Dec 26 2026, release 0.5.0)

- **New, fixed: `profiles.yml` was rendered without a sandbox in the web server.** A developer could put a template in it that ran Python there or read `ELTMO_SECRET_KEY`, also on an install with separate runners. Templates now run in a sandbox and see none of the app's own secrets.
- **H6 closed.** Values are masked everywhere they are shown (SQL page, Explore, reports, metrics, previews, profiles, failing rows, ingestion test loads), and a query that cannot be traced is masked instead of shown. See [governance.md](governance.md).
- **M1.** The first admin can now be created in the browser on any address, with a setup code that only the server's log shows.
- **New, fixed: the time limit of the SQL page did not stop a DuckDB query.** The limit interrupted the connection, but the query ran on a cursor, which DuckDB treats as a connection of its own. Anyone who may use the SQL page could keep a CPU busy with one query.
- **Public demo mode** (`ELTMO_PUBLIC_DEMO`, off unless set). Strangers get the viewer role on a server without real data, settings or secrets; routes are refused unless listed, and queries run in a separate process with limits. See [public-demo.md](public-demo.md). Known limit: it relies on the platform for protection from floods of traffic.
