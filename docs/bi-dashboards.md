# BI dashboards in lineage

Eltmo reads dashboards from your BI tool and joins them to the models they read, so lineage runs
**source → models → dashboard**, and a change that would break a dashboard is caught before it ships.
It reads dashboard *definitions* (which tables and columns each chart queries), never the data, and it
does not embed your BI tool. To build charts inside Eltmo, see [Reports](reports.md).

Open **Dashboards** (Discover) and choose **Connect a BI tool** (project admins).

## Supported tools

| Tool | Credentials | What it reads | Column level |
| --- | --- | --- | --- |
| Metabase | API key, or username and password | Dashboards, their saved questions, native SQL and query-builder questions (including questions built on other questions) | Yes: fields a question uses, and columns named in native SQL |
| Apache Superset | Username and password (database auth) | Dashboards, charts, datasets and virtual-dataset SQL | Yes, for columns named in a chart's settings; virtual datasets are traced through their SQL |
| Power BI | Microsoft Entra app (tenant ID, client ID and secret) allowed to use the Admin APIs | Reports and dashboards from workspace scans, and the Power Query that loads each dataset table | Table level. Columns are those the dataset holds, since Power BI does not say which a report uses |

Use a read-only account. Power BI needs the tenant setting that lets service principals use the read-only
admin APIs ("Enhance admin APIs responses with detailed metadata").

Looker and others are not built yet. A connector is one class in `backend/app/bi.py` with a `fetch()` that
returns dashboards, charts and the tables each chart reads; the rest (storage, matching, lineage, impact,
alerts) is shared.

## How credentials are kept

Passwords, API keys and client secrets are encrypted in the app database, the same way warehouse secrets
are, and shown masked. Any secret can instead be a vault reference such as `${vault:secret/data/bi#key}`,
`${aws-sm:...}` or `${azure-kv:...}` (see [secrets](secrets.md)).

## Syncing

**Sync now** reads everything from the tool and replaces the stored copy. Pick an interval (hourly, every
6 hours, daily) and the worker syncs on a schedule. If the tool can't be reached the earlier copy stays and
the connection shows the error.

## How dashboards are matched to models

Each chart's tables are matched to the project's models, sources, seeds and snapshots by schema and table
name (and database when the BI tool gives one). A bare table name matches only when it is unambiguous.
Matching happens when you look, against the branch or environment you are viewing, so production's view
shows production's models. A dashboard that reads no dbt node shows as *external*.

For each matched model Eltmo also checks that the columns the dashboard uses still exist. A dashboard
reading a missing column is *broken*.

## Where dashboards show up

- **Lineage:** dashboard nodes after the models they read. Pick a column in the column view to see the
  dashboards that read it, or something it feeds.
- **Pull request impact:** the CI comment and the CI page list the dashboards that sit behind a changed
  model, and mark one as **would break** when a model it reads is removed or a documented column it uses is
  dropped. Those count as "possibly breaking".
- **Data contracts:** dashboards are listed as consumers of a contracted model, next to its models and exposures.
- **Alerts:** channels can subscribe to *A synced dashboard reads a column that no longer exists*
  (`dashboard_broken`, checked after every sync, resolved when it is healthy again) and *A pull request
  would break a dashboard* (`dashboard_at_risk`).
- **dbt exposures:** **Write dbt exposures** writes `models/bi_exposures/<connection>.yml` into your
  workspace, one exposure per dashboard with `depends_on` filled from the match. Commit it from Git and the
  dashboards become part of the dbt project (docs, `dbt ls`, other tools), and all of dbt's own exposure
  handling applies. Running it again overwrites the file.

## Limits

- The Power BI, Superset and Metabase connectors were built against the tools' documented APIs and tested
  against mock servers, not live installations. Metabase's newer query format and Power BI's Power Query
  forms vary, so unusual queries may come through as table level or as *external*; tell us which.
- Columns from SQL are attributed to a table only when the query names the table, or reads only one.
- A model that dbt has removed also looks *external* after the next sync, since there is nothing to match;
  pull request impact catches the removal first.
