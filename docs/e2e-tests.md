# End-to-end tests

`e2e/` holds a [Playwright](https://playwright.dev) suite that drives the real app in a real browser:
sign-in and roles, the Develop IDE (SQL, YAML and Python), the SQL page, Git and pull requests, jobs, runs
(failed-run summaries and retry), environments, job runs and deployments, the catalog, lineage (including
column lineage), metrics, glossary, Monitor, data quality, health and cost, alerts, governance, data contracts,
dashboards, connections, access and assignments, settings, versions, ingestion and the onboarding wizard, plus
the newer pieces: Deploy lanes and jobs as files, releases, data products, usage and deprecations, on-call, compliance
reports and retention, and Compare to Prod in Develop.

These tests are **not** wired into GitHub Actions. Run them yourself.

## Run it locally

You need Node 20+, Python 3.11+ with the backend requirements and dbt (`dbt-core`, `dbt-duckdb`, `dlt`)
installed, and `git`.

```bash
cd e2e
npm ci
npx playwright install chromium     # once
npm test                            # the whole suite
npx playwright test tests/07-git.spec.ts   # one file
npm run report                      # open the HTML report of the last run
```

`npm test` starts a throwaway server itself (`e2e/scripts/serve.sh`, on port 8765) with sign-in on and an empty
data folder, builds the frontend if `frontend/dist` is missing, and then seeds it:

- an admin, a developer (`dev1`) and a viewer (`viewer1`) user,
- the `examples/retail_demo` project on DuckDB (copied to `e2e/.e2e-demo`, with `dev`, `stage` and `prod` targets),
- a clean `build` and a second `build` with bad data, so there are failing tests and failed runs to look at,
- a Development and a Production environment and a production job (a file in `.eltmo/jobs/` on `main`, as Production jobs are) that has run once, so developers, viewers and
  the catalog have artifacts to read,
- a bare Git repository standing in for GitHub, a stand-in GitHub REST API (for pull requests) and a stand-in
  weather API for the dlt demo pipeline, so nothing needs the internet except `dbt deps`.

A fresh seed takes a few minutes. While you iterate, reuse it: `E2E_KEEP_DATA=1 npx playwright test ...`
keeps the data folder and skips seeding. To start over, delete `e2e/.e2e-data`, `e2e/.e2e-demo` and `e2e/.e2e-git`.

If `hub.getdbt.com` is blocked (some sandboxes), the seed clones `elementary`, `dbt_expectations`, `dbt_date` and
`dbt_utils` from GitHub into `dbt_packages` instead.

When you change the UI, update the specs in the same pull request. The usual breakage: a page heading was renamed
(`support/pages.ts` lists every page and its heading), a plain input became a searchable `Combobox` (use
`getByRole('combobox', { name })` and pick an option), or a button moved to another page (commit and pull request
now live on Deploy).

The tests run in one worker, in file order, and share the seeded data. Files that change state clean up after
themselves; if a run is killed half way, reseed.

## Run it against a deployed app

```bash
BASE_URL=https://your-eltmo.example.com \
E2E_ADMIN_USER=admin E2E_ADMIN_PASSWORD=... \
E2E_DEVELOPER_USER=... E2E_DEVELOPER_PASSWORD=... \
E2E_VIEWER_USER=... E2E_VIEWER_PASSWORD=... \
E2E_PROJECT_NAME="Retail demo" \
npm test
```

With `BASE_URL` set nothing is started or seeded. The suite expects the project named `E2E_PROJECT_NAME` to exist,
signs in with the accounts you give it (create a developer and a viewer for the purpose), and skips the tests
that need the local stand-ins (Git and pull requests). Tests that create things (jobs, users, glossary terms)
remove them again, but run against a test install, not a production one.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `BASE_URL` | none | Test an app that is already running instead of starting one |
| `E2E_PORT` | `8765` | Port of the local server |
| `E2E_GITHUB_PORT`, `E2E_WEATHER_PORT` | `8766`, `8767` | Ports of the stand-in GitHub and weather APIs |
| `E2E_PYTHON` | `python3` | Python that runs the backend (needs the backend requirements and dbt) |
| `E2E_KEEP_DATA` | unset | Keep the data folder and skip seeding |
| `E2E_REUSE_SERVER` | unset | Use a server already listening on `E2E_PORT` |
| `E2E_DATA_DIR` | `e2e/.e2e-data` | Data folder of the local server |
| `E2E_ADMIN_USER`, `E2E_ADMIN_PASSWORD` | `admin`, `E2e-admin-pass-1` | Admin account (also for the developer and viewer: `E2E_DEVELOPER_*`, `E2E_VIEWER_*`) |
| `E2E_PROJECT_NAME` | `Retail demo` | Name of the project under test |

The stand-in GitHub is reached through `ELTMO_GITHUB_API_URL`, a setting of the app itself (default
`https://api.github.com`).

## Layout

```
e2e/
  playwright.config.ts     config; starts the server unless BASE_URL is set
  scripts/serve.sh         the throwaway server
  support/                 seed (global-setup), fixtures, helpers, stand-in GitHub and weather APIs
  tests/NN-*.spec.ts       the specs, one area each (10-recent-features covers releases, products, usage, on-call and more)
```

Failures keep a screenshot and a trace in `e2e/test-results/`; open a trace with
`npx playwright show-trace <path>/trace.zip`.
