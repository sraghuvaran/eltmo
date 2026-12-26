# Entity data health

Every source, dlt pipeline, model, seed, snapshot, exposure and BI dashboard has one status:
**healthy**, **warning**, **failing** or **unknown**. Code: `backend/app/entity_health.py`.

It reuses what Eltmo already records, nothing new is measured:

| Signal | Source | Fails when |
|---|---|---|
| Latest build | latest run result of the node (dlt: latest pipeline run) | error / failed |
| Tests | dbt tests and unit tests on the entity | any fails (warns on `warn`) |
| Anomaly monitors | Elementary and dbt-expectations monitors | fail (warn on `warn`) |
| Freshness | sources: `dbt source freshness` (`target/sources.json`). Models: age of last good build | past `meta.freshness_hours` (fails); older than 7 days with no limit (warns) |
| Data contract | latest contract check | breached (warns on warning) |
| Drift | latest profile against the previous one | profile drift flagged `bad` (warns on `warn`) |
| Sync | BI dashboards | a chart reads a column that no longer exists |

Any failing signal makes the entity failing, else any warning makes it warning, else one passing signal
makes it healthy. With no signals it is unknown. Set a model's freshness limit with
`meta: {freshness_hours: 12}`.

**Upstream propagation.** An entity whose own signals pass, or that has none (a dashboard), shows
**warning** with the reason "Upstream failing: <name>" when anything it reads fails. The entity page lists
the culprits and what is downstream of it.

**Where it shows.** Catalog (Health column and "Unhealthy data" filter), search results, lineage cards and
the node panel, the entity page (Data health tab), and Health and cost, which opens on a list of every entity.

**History.** The worker keeps a snapshot once a day per project and environment (`health_snapshots`), shown
as a 30 day strip on the entity page.

API: `GET /api/projects/{id}/entity-health` and `/entity-health/entity?uid=`. Catalog and lineage responses
carry `health` on each node. Results are cached for 10 seconds per environment.
