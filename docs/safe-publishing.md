# Safe publishing (write, audit, publish)

A normal dbt run writes straight into the schemas people read, so a failing test is found after bad
data is already there. With **Publish safely** a job builds somewhere hidden first.

Open a job, then **Options → How results are published → Safely**. In a job file: `publish_mode: wap`.

## What happens in a run

1. **Write.** The job's dbt steps run against a copy of the target schema with `__wap` added
   (`analytics` becomes `analytics__wap`, `analytics_marts` becomes `analytics__wap_marts`). A first
   `dbt parse` checks that every model and seed would land under that hidden schema; a
   `generate_schema_name` macro that ignores `target.schema` is caught here, before anything is built.
   dlt steps are not changed: they load raw data.
2. **Audit.** Every step must succeed. `dbt build` runs tests as it goes and stops on a failure; add a
   `dbt test` step last for more. A step set to *continue on failure* that failed also holds the publish back.
3. **Publish.** One database transaction moves the finished tables and views into the live schemas.
   On PostgreSQL this is a metadata change (`ALTER ... SET SCHEMA`, no copying); on DuckDB the tables are
   copied and the views recreated. Readers see the old tables until the commit and the new ones right after it.

If anything fails, **the live schemas are exactly as they were**. The hidden copy stays so you can query
it (`select * from analytics__wap.orders`) until the job's next run, which drops it first. The run page says
what happened: "Published N tables and views into …" or "Not published. The live schemas were not touched…".

## What to know

- **Warehouses:** PostgreSQL and DuckDB. The job refuses to run on others (Snowflake, BigQuery, Databricks and
  Redshift are not supported yet).
- **Whole project only.** The hidden copy has to be complete, so `build`, `run` and `seed` steps cannot use
  `--select` / `--exclude` or "only what changed". Put partial builds in a normal job.
- **Incremental models rebuild in full** because the hidden copy starts empty. Use safe publishing for jobs
  that rebuild everything; keep large incremental jobs on direct publishing.
- **Snapshots are not allowed:** they keep their history in the live schema. Put them in their own job.
- **Models you removed** are left in the live schema, as with a normal dbt build.
- **Grants** set by dbt `grants:` config are applied to the new tables when they are built. Grants you set by
  hand on the old tables are not carried over.
- **Catalog and lineage** describe the live schemas: after publishing, the run's artifacts are rewritten to
  the live names.
- **Same checkout, same connection.** It cannot be combined with a target override on a job.

Tests: `backend/tests/test_publish.py` (a DuckDB end-to-end run through a failing and a passing build; the
PostgreSQL swap runs when `ELTMO_TEST_PG_DSN` points at a server).
