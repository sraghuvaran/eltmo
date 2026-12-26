# Data products, usage and deprecations

Three pages under **Govern** help a team run its data like a product: say what is published, see who uses it, and
retire what nobody needs without breaking anyone.

## Data products

A data product is a group of models one team publishes together. It is a YAML file in `products/`, so it is reviewed
in a pull request like code:

```yaml
kind: DataProduct
name: customer_360
title: Customer 360
description: One row per customer with orders and lifetime value.   # markdown
audience: Marketing and customer success        # who it is for
questions:                                      # what it answers
  - Which customers buy most?
limits: Guest checkouts are not included.       # markdown: what to know before using it
domain: customer
owner: ana@example.com
team: growth-analytics
status: active            # draft | active | deprecated
models: [dim_customers, fct_orders]   # model names or unique ids
contract: customer_360    # optional: the name of a data contract
targets: {}               # quality targets, e.g. {min_test_pass_pct: 100, max_age_hours: 24}
links:
  - {title: Runbook, url: https://example.com/runbook}
```

Create and edit them on **Data products** (written to your workspace; commit from the Git page). Models show which
products they belong to on their Catalog page. Everybody who can open the project reads the product page, Consumers
included. It has two parts:

* **Business**: what the product is for, who it is for, the questions it answers, known limits and links, as written in
  the file. Eltmo adds what it knows by itself: what each dbt metric means and how it is worked out, with a link to
  Explore; when the tables were last built (the oldest one counts) and whether they are healthy; what each table is; and
  who relies on it (downstream models, exposures, reports, synced dashboards).
* **Technical**: the models with what one row stands for (from the primary entity or a uniqueness test), health, last
  build, certification, owner, tests, documentation and a link to their lineage; how the tables connect; the data
  contract; quality targets; and a readiness list (owner, description, documented, tested, certified, active contract).

### How the tables connect

A product lists models; it does not say how they join. The page reads that from three places: the entities of dbt semantic
models, `relationships` tests, and foreign keys in model contracts. Explore and Ask join on **entities only**, so a
connection that is only tested or declared is marked *not usable by metrics yet*. A model that nothing ties to the others is
named. Where the names of columns suggest a connection that nothing declares, it is shown as a guess.

**Set it up** drafts what is missing: an entity on both sides and, for a model that has no semantic model, one with its key
and the columns people would split numbers by. Numbers, keys and sensitive columns are left out. You see the exact change
first, with a warning when no test says that the key is unique, because a key with doubles counts numbers twice. Saving
writes it to your workspace; it counts after the next build. No AI is involved. Connections on more than one column or on an
expression have to be written by hand, and a project without a calendar table (a
[time spine](https://docs.getdbt.com/docs/build/metricflow-time-spine)) needs that first.

With [AI](ai.md) turned on there is more help. **Draft it** in the form suggests which models belong together and writes the
texts that are still empty (what it is for, who it is for, questions, known limits); you review it and save. **Ask this product** on its page answers a question with a chart. It uses
only dbt metrics that are worked out from the product's own models, so it shows only when there are some. To split a
number by something that lives in another model (revenue by the customer's country), add that model to the product or ask
in Explore. The numbers follow the same access and masking rules as Explore. Choosing the owner, the status and the
certification stays with people.

`targets:` is where a product's quality targets live: the objectives of [quality targets](data-quality.md#quality-targets)
(`min_quality_score`, `min_test_pass_pct`, `max_failing_tests`, `min_test_coverage_pct`, `max_age_hours`,
`min_build_success_pct`, `max_open_issues`) and `critical: true` to page on-call when one is missed. They are scored
against the product's models on Data quality > Targets, and a miss shows on the Issues page. Write them in the file;
there is no second place to keep a product's targets.

## Usage

**Usage** counts reads per table, user and day, from two sources:

* **Eltmo**: queries on the SQL page and the Catalog data preview, in every warehouse.
* **Warehouse query log**: Snowflake (`account_usage.query_history`), BigQuery (`INFORMATION_SCHEMA.JOBS_BY_PROJECT`),
  Databricks (`system.query.history`) and Redshift (`sys_query_history`). It also catches BI tools and notebooks.
  The connection's own user and queries tagged by dbt are left out, because those are builds. Add other build users
  (Airflow, Fivetran) in Usage > Settings. The log is read every 6 hours (and with **Read warehouse log now**). Reading it
  needs the privilege to see it, for example `IMPORTED PRIVILEGES` on the `SNOWFLAKE` database; if it fails, the page
  shows the warehouse's error.

PostgreSQL and DuckDB keep no per-query log, so only Eltmo queries are counted there. Only counts are stored, never the
query text. These adapters have only been tested against mocked drivers, not real accounts.

A table with no reads in the window (default 60 days) is **not queried**. It is **safe to retire** only when also
nothing downstream is queried, no dashboard, metric or exposure reads it, it has no registered contract consumer, and it
is not a public model. Otherwise the page says what is in the way. With less history than the window, treat the result as
provisional (the page says so).

## Deprecations

**Deprecations** (or *Deprecate…* on a model, or on a row of Usage) starts the workflow:

1. It writes dbt's `deprecation_date` plus `meta: {certification: deprecated, replaced_by: ...}` into the model's YAML in your
   workspace. Commit it through the usual pull request.
2. It works out who is affected: downstream models and dashboards, contract consumers, owners, and people who queried the
   model in the last 30 days.
3. Those people are emailed. The page lists who was reached and who was not, with the reason, and can try again. Alert
   channels that subscribe to **A model is deprecated** are told too (Alerts and SLAs > channel > events).
4. The model page shows a banner (with the replacement), and models that read it show a warning.

There is a minimum notice (default 14 days, admins change it on the page); admins may override it. People
click **I have seen this** to acknowledge. A deprecation becomes **ready to remove** when its date has passed, nobody has
queried the model since it was announced, and nothing downstream still reads it. Removal itself is an ordinary pull
request; when the model disappears from the manifest the deprecation closes by itself. A pull request that removes a model
other teams read without a deprecation, or before its date, is flagged in PR checks as a breaking change. Models marked
deprecated in YAML without an announcement are listed so they can be announced.
