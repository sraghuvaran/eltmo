# Data profiling and data quality

Eltmo does not ship its own test framework. dbt runs the tests, [Elementary](https://github.com/elementary-data/dbt-data-reliability)
watches for anomalies and dbt-expectations adds richer checks. Eltmo adds profiling and the parts around them.

## Profiling

Open a model, seed, snapshot or source in the catalog and choose **Profile and quality**, or use **Data quality → Profiling**.
A profile has row count, and per column: null rate, distinct count, min, max, mean, standard deviation, string lengths, top values and a
10-bucket histogram. Every profile is stored, so the page shows the row count trend and what changed since the last one (row count
swings of 25% or more, new or dropped columns, type changes, nulls up 10 points, a unique column that has duplicates).

* **How it works.** Plain SQL aggregates run in your warehouse (PostgreSQL, DuckDB, Redshift, BigQuery); only the summary comes back.
  Libraries such as ydata-profiling or whylogs pull rows into pandas, so they were left out.
* **Cost.** One exact `count(*)`, then, above *Sample above N rows* (default 100,000), every query reads a sample:
  `TABLESAMPLE SYSTEM` with a fixed seed on PostgreSQL and DuckDB, `TABLESAMPLE SYSTEM` on BigQuery, a `random()` filter on Redshift.
  Rates and distinct counts of a sampled profile are estimates and marked "sample". Statements time out after 120 seconds and only
  the first *Columns per table* (default 50) are profiled. Views are skipped on schedules unless you tick **Views**.
* **Schedule.** Each environment has its own schedule: pick the environment in the picker and tick *Profile on a schedule*.
  Nothing is profiled until you choose tables: tick **On schedule** for each table in the list, or tick **Every table** to
  include them all (then untick the ones to leave out). A table can have its own cron and its own *Sample above* size;
  left empty, it uses the environment's defaults. Each table keeps its own time: once a minute Eltmo looks for tables
  whose schedule fired since they were last profiled and profiles them one after another (up to *Tables per run*; the rest
  wait for the next minute), so tables on different schedules never all run at once. A table profiled by hand after its
  schedule fired is not profiled again until it next fires. *Profile everything now* still profiles every table that is not
  taken off. A schedule switched on before tables could be picked keeps profiling every table. In Development the
  schedule profiles the tables of the workspace of whoever last saved the settings, so tables on their branch are found.
* **After a job.** Tick *Profile what this job built or loaded* on a job. After a successful run Eltmo profiles the models,
  seeds and snapshots its dbt steps built and the sources its dlt pipelines load into, in the job's environment.
* Profiles belong to the environment you are viewing, so production's profile is separate from your development schema's.

### Only new rows after the first profile

The first profile of a table reads every row (or a sample). After that, a table with a column that says when a row arrived
is profiled incrementally: Eltmo reads only rows newer than the last profile and merges their statistics into the stored
ones. That column (the watermark) is, in order:

1. the column picked under **New rows by** on the node's profile (or *Always profile every row*),
2. a source's `loaded_at_field`, or the column an incremental model filters on
   (`where loaded_at > (select max(loaded_at) from {{ this }})`),
3. dlt's `_dlt_load_id`, or a timestamp named `_loaded_at`, `loaded_at`, `_etl_loaded_at`, `ingested_at`, `inserted_at`,
   `created_at` or `updated_at`.

Only sources and incremental models get a watermark automatically. A table or view model is rebuilt on every run, so its old
rows can change; it is profiled in full unless you pick a column. Snapshots and seeds are always profiled in full.

What is merged: row counts, nulls, min and max, mean and standard deviation (from sums), zeros, negatives, string lengths, empty
strings, true rates and histograms. A column with up to 200 different values keeps every value's count, so its distinct count
and top values stay exact. A column that was unique is checked against the old rows, so new duplicates are found. Other
distinct counts are estimates after an incremental profile (shown with ≈). The row count is always an exact `count(*)`.

A full profile runs instead, and the profile says why, when:

* you click **Full profile** (one table) or **Full re-profile** (all tables),
* the exact row count is not the old count plus the new rows, which means rows were updated or deleted (a dlt merge, a
  `dbt run --full-refresh`, a delete),
* columns were added, removed or changed type, or the table moved,
* more new rows arrived than the sample size of an exactly profiled table,
* the full profile every *N* days (default 7, 0 for never) is due.

A table sampled in its full profile samples the new rows at the same rate, so the merged figures stay comparable.

## Suggested tests

From the newest profile Eltmo suggests `not_null` (no nulls), `unique` (key-like names whose values are all different),
`accepted_values` (up to 10 values, not on sampled profiles), `relationships` (a `customer_id` and a `customers` model), and a
non-negative range for amount-like columns (dbt_utils or dbt-expectations, whichever the project has). Tests the model already has
are left out. **Add to YAML** writes the selected tests into the model's schema file in your workspace, keeping comments and layout,
and uses `arguments:` for dbt 1.10+. Review and commit them from Git.

## Elementary monitors from the UI

For a node, Eltmo lists the Elementary monitors it already has and the ones it could have: volume, freshness, schema changes,
dimension volume and per-column metrics (null count, min, max, average, …). It picks a timestamp column from the profile
(`updated_at`, `loaded_at`, … first). **Enable** writes the monitor into the YAML like a normal test. Elementary's own package
(see Packages) must be installed; Observability already reads its results.

## Failing rows

**Data quality → Tests and failures** lists every test with its latest result. **Failing rows** runs the test's SQL read-only and shows
the rows that fail (or reads the `store_failures` table when the test stores them), with the total count. The test's SQL comes from
the manifest or `target/compiled`, so run `dbt compile` or `dbt test` once. Needs the developer role, because the rows are real data,
and every view is written to the audit log.

## Quality scores

Per model, 0 to 100: 40 test results (share of its tests whose latest run passed), 25 coverage (a tested key, columns with a test),
15 Elementary monitors (volume, freshness, schema changes), 20 profile (profiled within a week, no drift since the last one).
Values of columns tagged sensitive in Governance (min, max, top values, histograms, failing-row cells) are hidden from people who may not see them, and suggested accepted_values never reveal them. Columns whose names look sensitive but are untagged get a "looks like" hint.

Models are grouped by domain: `meta.domain`, else the dbt group, else the folder under `models/`. The project score is kept once a
day, which gives the trend chart.

## Set up Elementary in one click

Observability > Data quality (Elementary) shows a **Set up Elementary** button until the Elementary tables exist in the
warehouse. It adds `elementary-data/elementary` and `dbt_expectations` to `packages.yml`, adds
`models: elementary: +schema: elementary` to `dbt_project.yml`, then runs `dbt deps`, `dbt run --select elementary`
and `dbt build` in the caller's workspace (`POST /api/projects/{id}/observability/elementary/setup`). Commit the two
changed files so teammates and CI get them. Metrics appear after the build, because Elementary records test and run
results through its on-run-end hook; run `dbt build` again to add history.

By hand, in your own dbt project:

1. `packages.yml`: add `elementary-data/elementary` (`>=0.18.0,<0.19.0`).
2. `dbt_project.yml`: `models: elementary: +schema: elementary`.
3. `dbt deps`, then `dbt run --select elementary`, then `dbt build`.

The Retail demo ships with this already; a demo registered before this change is upgraded and rebuilt once at start-up.


## Quality targets

A score tells you how a model is doing. A **target** says what is good enough, for a group of models, and shows whether they meet it. **Data quality > Targets** is the scorecard for the environment you picked.

Targets are a file in the repository, `.eltmo/quality-targets.yml`, so a change is reviewed in the same pull request as the models and each environment reads its own branch. The editor on the page writes the file in your workspace; commit it from Git.

```yaml
targets:
  - name: finance-marts          # stable id
    title: Finance marts
    owner: ana
    critical: true               # a miss pages on-call (default: a warning on the Issues page)
    select:                      # every key narrows; a list means any of
      domain: finance            # meta.domain, dbt group, or folder under models/
    objectives:
      min_quality_score: 85
      min_test_pass_pct: 100
      max_failing_tests: 0
      min_test_coverage_pct: 100
      max_age_hours: 24
      min_build_success_pct: 98
      max_open_issues: 0
```

**Where targets live.** A target for a [data product](data-products.md) goes in the product's own file, under `targets:`, with the same objectives (and `critical: true`), and covers the product's models. `.eltmo/quality-targets.yml` is for groups of models that are not products. If the same id exists in both, the file wins. The Targets tab shows both and links each product target to its product; the editor on the page only changes the file.

```yaml
# products/customer_360.yml
targets:
  critical: true
  min_test_pass_pct: 100
  max_age_hours: 24
```

Selectors: `models` (names), `domain`, `group`, `tag`, `path` (folder prefix), `owner`, `team`, and `product` (a data product by name, or `meta.data_product` on the model). Objectives, all optional:

| Objective | Measured as |
|---|---|
| `min_quality_score` | average [quality score](#quality-scores) of the models |
| `min_test_pass_pct`, `max_failing_tests` | the latest result of every dbt test on the models |
| `min_test_coverage_pct` | share of models with at least one test |
| `max_age_hours` | the oldest successful build; a model never built successfully fails it |
| `min_build_success_pct` | share of each model's last 30 builds that succeeded |
| `max_open_issues` | models with a failing or warning signal on the Issues page |

Only the quality score includes anomaly-monitor points, which are zero where Elementary is not installed (for example on DuckDB). Targets that use the test, freshness and build objectives work everywhere.

Each target shows its objectives with the actual value and the worst offenders, and how many of the last days it was met (kept once a day). A target that was met and is now missed sends `target_missed` to subscribed channels, and shows on the Issues page.
