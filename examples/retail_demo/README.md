# Retail demo (dbt project)

A realistic dbt project for showing what Eltmo can do. It models a fictional outdoor-gear retailer, **Cedar & Pine Outfitters**, that sells online, in an app, in 8 stores and on marketplaces.

| Layer | Models | What's in it |
| --- | --- | --- |
| Sources | 21 tables in 7 systems | shop, catalog, operations, marketing, web, support, finance (loaded from seeds) |
| Staging | 21 | Clean, typed, renamed copies of each source table |
| Intermediate | 30 | Order enrichment, customer history, RFM, cohorts, attribution, inventory, supplier lead time |
| Marts | 53 | Core dims and facts, plus finance, marketing, product, operations, customer and executive marts |

It also includes:

- **About 90 data tests** (unique, not_null, relationships, accepted_values, a custom `not_negative` test), 2 singular tests and a **unit test**.
- **dbt Mesh governance:** 7 groups with owners, public/protected/private access, and enforced **contracts** on `dim_customers`, `dim_products` and `fct_orders`.
- **Semantic layer:** 2 semantic models and 9 metrics (revenue, gross margin %, AOV, cumulative revenue...).
- **5 exposures:** dashboards, a board pack, an internal app and an ML model.
- **Source freshness** checks, and PII flags in `meta`.
- Cross-database macros, so the same code runs on **DuckDB and PostgreSQL**.

The project needs no dbt packages, so it builds without a download. To add Elementary (PostgreSQL and the cloud warehouses, not DuckDB), use **Monitor > Observability > Data quality > Set up Elementary**.

## Run it

```bash
python scripts/generate_data.py          # optional: seeds are already committed
dbt seed  --profiles-dir .
dbt build --profiles-dir . --exclude resource_type:seed
dbt docs generate --profiles-dir .
```

Use `--target postgres` for PostgreSQL. It reads `PGHOST`, `PGUSER`, `PGPASSWORD` and `PGDATABASE` (default database `retail_demo`).

## Demo script

1. Start Eltmo and run `python scripts/simulate_history.py`. It registers the project and runs 8 commands through the app. One of them simulates a bad upstream load (`demo_inject_issues: true`), so you get a realistic failure and recovery.
2. **Overview:** project health, test pass rate, failing models and quick actions.
3. **Catalog:** search "revenue", open `fct_orders`, and see its contract, owner, tests, row count and data preview.
4. **Lineage:** focus `exec_kpi_monthly`, then trace the `net_revenue` column back through the marts and intermediate models to the raw `raw_order_items` source.
5. **Runs:** open the failed run. The duplicate `payment_id` test failed, and 77 downstream nodes were skipped.
6. **Governance:** see groups, owners and contracts, cross-group references, and the metric definitions.
7. **Develop:** create a new model with tests in the builder, then build it with its parents (`+model_name`).
