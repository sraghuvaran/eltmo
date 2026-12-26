# Contributing to Eltmo

Eltmo is licensed under [Apache-2.0](LICENSE). We use the [Developer Certificate of Origin](DCO) (DCO) instead of a contributor agreement: you keep your copyright, and you certify that you have the right to submit your change under the project's license.

Bugs and ideas go in [issues](https://github.com/sraghuvaran/eltmo/issues); for anything bigger than a small fix, please open one before you build it, so nobody works for nothing. Security problems go through [SECURITY.md](SECURITY.md), never an issue. Everyone follows the [code of conduct](CODE_OF_CONDUCT.md).

## Set up

You need Python 3.10+ (3.13 is what the image uses), Node 22 and git.

```bash
git clone https://github.com/sraghuvaran/eltmo.git && cd eltmo
python3 -m venv .venv && . .venv/bin/activate
pip install -r backend/requirements-dev.txt      # the app, dbt with DuckDB and PostgreSQL, the test tools

(cd backend && uvicorn app.main:app --port 8000 --reload)     # terminal 1: the API
(cd frontend && npm ci && npm run dev)                        # terminal 2: the web app, on http://localhost:5173
```

It opens in single-user mode without sign-in. The setup guide offers a sample project that builds on DuckDB with nothing else to install. App data is in `~/.eltmo`; set `ELTMO_DATA_DIR` to keep a test install apart.

## Test

```bash
cd backend && pytest                              # everything: real dbt builds on DuckDB, about 15 minutes
cd backend && pytest tests/test_governance.py     # one file, while you work
cd frontend && npm run build && npm run lint      # type check, build, lint
```

The PostgreSQL tests are skipped unless a server is reachable (see the README). Browser tests: [docs/e2e-tests.md](docs/e2e-tests.md).

## Find your way

`backend/app/main.py` has the API routes, and each feature has a module next to it and usually a test file of the same name. `frontend/src/pages/` has a file per page. Every feature has a page in [docs/](docs/index.md); change it together with the code.

- A change to the app's own database is a new numbered migration in `backend/app/migrations.py`. Released ones never change.
- New settings are called `ELTMO_*`. The older names in the code (`DATAKILN_*`, `DBT_STUDIO_*`) are only there so old installs keep working.

## Sign your commits

Add a `Signed-off-by` line to every commit by committing with `-s`:

```
git commit -s -m "Fix the thing"
```

This adds `Signed-off-by: Your Name <you@example.com>`, which must match the commit's author and use your real name. Forgot? Fix the last commit with `git commit --amend -s --no-edit`, or several with `git rebase --signoff origin/main`, then force-push your branch.

Check your branch before opening a PR:

```
scripts/check-dco.sh origin/main
```

Maintainers run the same script on every PR. GitHub Actions is not required: you can also install the free [DCO GitHub App](https://github.com/apps/dco) on the repository, which checks pull requests without using Actions minutes.

## Other rules

- Only submit code you may license under Apache-2.0. Don't paste code from GPL, AGPL, SSPL, BSL, ELv2 or other source-available projects.
- A new dependency must be Apache-2.0, MIT, BSD or similar. Read [docs/licensing.md](docs/licensing.md) first and add it to `THIRD_PARTY_LICENSES.md`.
- Don't use "dbt" in names of products, packages or domains, and don't use dbt Labs' logos (see docs/licensing.md).
