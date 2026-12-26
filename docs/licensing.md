# Licensing review

Audit date: 2026-12-17. This is an engineering review, **not legal advice**. Have a lawyer confirm before you sell or host Eltmo for other companies.

## Bottom line

Everything Eltmo installs or ships today is Apache-2.0, MIT, BSD or similar permissive software, so you can use it, change it, put it in a Docker image, a Helm chart and VM installs, and offer it to teams or companies (including as a hosted service) without paying anyone or releasing your own changes. The things to watch are small and listed below.

## Eltmo's license

**Apache-2.0 (see `LICENSE`).** It is what dbt Core, dlt, Elementary, MetricFlow and Recce use, so users and companies are comfortable with it. It includes a patent grant and has no copyleft. All dependencies are compatible with it. Contributions use a DCO sign-off (`DCO`, `CONTRIBUTING.md`, `scripts/check-dco.sh`); no CLA.

## What is fine

| Area | Result |
|---|---|
| dbt Core 1.x and adapters (postgres, duckdb, redshift, bigquery, snowflake, databricks) | Apache-2.0. dbt Core 1.12 also installs `dbt-core-experimental-parser` (a dbt Labs binary); its package metadata says Apache-2.0. |
| dlt | Apache-2.0 (dlt+ is a separate commercial product and is not used) |
| MetricFlow / dbt-metricflow | Apache-2.0 today (it was BSL 1.1 in 2024-25 and was relicensed to Apache-2.0 in Oct 2025). `requirements.txt` now requires `dbt-metricflow>=0.16`, the verified Apache-2.0 line, so an old BSL release can't be installed |
| Elementary (`elementary-data`, dbt package) | Apache-2.0. Elementary Cloud is separate and not used |
| dbt packages: dbt-expectations, dbt_utils, dbt_project_evaluator, codegen, audit_helper, dbt_date | All Apache-2.0 (LICENSE files checked). They are downloaded by users' own `dbt deps`, not shipped by Eltmo |
| SQLFluff, sqlglot, FastAPI, uvicorn, pydantic, DuckDB, cryptography, OpenTelemetry, Snowflake/Databricks/BigQuery/Redshift drivers | MIT, BSD or Apache-2.0 |
| Recce (planned) | Apache-2.0 (see "Recce" below) |
| Frontend (React, React Router, xyflow, dagre, CodeMirror, etc.) | MIT/ISC/BSD/Apache; 0 copyleft in the production bundle. Vite, TypeScript, oxlint, lightningcss (MPL-2.0) are build tools and not shipped |
| Postgres image (PostgreSQL License), k3s and Helm (Apache-2.0), tini (MIT) | Fine |
| Evidence (`evidence` program 0.16.0, copied unchanged from `evidencedev/serve`) | MIT; its notice is in THIRD_PARTY_LICENSES.md. It renders Reports. Evidence Studio, the paid service, is separate and not used. Its name is used only to say what renders the pages |
| dbt Agent Skills (three folders in `backend/app/ai_skills`) | Apache-2.0, copied unchanged with the license |
| Metabase, Apache Superset, Power BI | Eltmo only calls their REST APIs and does not bundle or link them. Metabase's open edition is AGPL-3.0, which would only matter if Eltmo shipped or embedded Metabase (it must not). Superset is Apache-2.0 |
| Fonts and images | Gabarito, Inter and JetBrains Mono (SIL Open Font License 1.1, unmodified) are bundled through `@fontsource-variable`; the license text is in THIRD_PARTY_LICENSES.md. No CDN assets; the only image is the project's own `favicon.svg` |

Full package list with versions: [THIRD_PARTY_LICENSES.md](../THIRD_PARTY_LICENSES.md).

## Things to handle

1. **Redis.** The example add-on uses Valkey (`valkey/valkey:8`, BSD-3-Clause, Redis-compatible) and not `redis:7`, which now means 7.4+ under RSALv2/SSPL, source-available licenses that restrict offering Redis as a service. Eltmo itself does not use Redis.
2. **LGPL libraries.** `psycopg2-binary` (installed by `dbt-postgres`) and `PyGithub` (installed only by the optional Recce) are LGPL-3.0. That is fine when they stay separate, unmodified, replaceable packages, as they are in the Docker image. Do not copy their code into Eltmo or freeze everything into a single static executable (for example PyInstaller) without checking first.
3. **Weak copyleft (MPL-2.0).** certifi, pathspec, orjson, tqdm are file-level copyleft: unmodified use needs nothing. `text-unidecode` is Artistic-1.0 or GPL; we take the Artistic license.
4. **GPL in the container image.** `git` (GPL-2.0) is in the base image, which is normal for a Debian image. Keep the image's license files in place and do not strip `/usr/share/doc`. You do not need to open source Eltmo because of this.
5. **Do not bundle the dbt "Fusion"/v2 binary or the dbt VS Code extension.** They are under dbt Labs' proprietary Product License, which among other things restricts how you can offer them as a managed service. Eltmo removed Fusion; keep it that way. (The Apache-2.0 parts of dbt v2 are fine.)
6. **Trademarks.** "Eltmo" is clear of dbt's marks. dbt Labs' guidelines forbid using "dbt" in your own product, company, domain or handle names, but allow truthful descriptive use ("for dbt Core", "dbt models"). Rules for us: never put "dbt" in a product, domain, repo or package name (the CSRF header still accepts the `dbt-studio` value of an early version, for old clients); don't use dbt Labs' logos; keep the disclaimer in the README and `NOTICE`; say "dbt, dbt Core and dbt Cloud are trademarks of dbt Labs, LLC". For commercial offers, dbt Labs expects commercial users of the marks to ask permission, so send them a short note if you sell a hosted product. The same descriptive-only rule applies to Snowflake, Databricks, Metabase, Recce, Elementary and others.
7. **Telemetry and privacy (off by default).** Not a license issue, but enterprises ask. The image, Compose, Helm and VM installs set `DO_NOT_TRACK=1`, `DBT_SEND_ANONYMOUS_USAGE_STATS=false` and `RUNTIME__DLTHUB_TELEMETRY=false`, and dbt and dlt runs started by the app set them too. Eltmo only uses Elementary as a dbt package (the `edr` CLI, which has its own tracking switch, is not run). When Recce is added, disable its analytics and never enable Recce Cloud sync. Users can opt back in by overriding the variables.
8. **Per-user installs.** Users install their own warehouses' drivers and dbt packages from PyPI and the dbt Hub; their terms apply to them. Snowflake, Databricks, Google and AWS driver terms are standard Apache-2.0 and do not restrict reselling Eltmo.

## Recce

No blocker found. Recce is Apache-2.0 and OK to install, and it can run locally against the project's artifacts. Install it as an optional extra (or in its own venv) so the LGPL `PyGithub` it pulls in stays out of the core image, disable its analytics, and do not use Recce Cloud.

## Re-checking after you add a dependency

```
python -m venv /tmp/lic && /tmp/lic/bin/pip install -r backend/requirements.txt dbt-core dbt-postgres dbt-duckdb dbt-redshift dbt-bigquery dbt-snowflake dbt-databricks pip-licenses
/tmp/lic/bin/pip-licenses --format=csv --with-urls
cd frontend && npm ci && npx license-checker-rseidelsohn --production --summary
```

Reject or ask before adding anything labelled GPL, AGPL, SSPL, BSL, ELv2, RSAL, "Commons Clause" or "non-commercial". LGPL and MPL are fine when used as unmodified libraries.
