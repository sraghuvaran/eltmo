# Templates and the business glossary

## Model templates (scaffolding)

In **Develop**, choose **From template** (next to **+ New model**). Pick a template, fill in its fields,
then **Preview files** to see every file it would write. **Create files** writes them into your
workspace; it never overwrites a file that already exists.

| Template | What it writes |
|---|---|
| Sources from a warehouse schema | `models/staging/<source>/_<source>__sources.yml` listing every table and column in a schema (read from the warehouse's information schema). |
| Staging model for a source | `stg_<source>__<table>.sql` selecting and renaming every column, plus a `.yml` with the key tested `unique` and `not_null`. |
| Incremental model | An incremental model on a unique key (or several, comma-separated) and an updated-at column, with `is_incremental()` filtering. Choose how rows are added (merge, delete+insert, append, insert_overwrite), a look-back window in days for late-arriving rows (uses `dbt.dateadd`, so it works on every warehouse) and what to do when columns change. The key and updated-at column are suggested from the model's columns. |
| Snapshot | A YAML snapshot (type 2 history) using the `timestamp` or `check` strategy (`all` compares every column). Choose what happens to rows deleted at the source (`hard_deletes`: ignore, invalidate, new_record) and the snapshot schema. |
| Dimension | `dim_<entity>`: one row per key from a model, key tested. |
| Fact | `fct_<name>`: a base model joined to dimensions, with `relationships` tests on each key. |
| Staging for a whole schema or dlt load | Pick a schema (for dlt, the pipeline's dataset), tick the tables, and get the source YAML plus a `stg_<source>__<table>` model and YAML for each one, in one click. `id` becomes `<table>_id` and is tested; columns that are not plain identifiers are quoted and renamed. For a dlt load (detected from `_dlt_loads` / `_dlt_load_id`) the `_dlt_*` tables and the `_dlt_load_id` column are left out; child tables (`orders__items`) keep `_dlt_id` as their tested key and `_dlt_parent_id` as the link to the parent. Run it again when new tables arrive: only new files are written and new tables are added to the existing source YAML. Nothing is overwritten. No parse needed first. |
| Unit tests (mock rows) | Pick a model; the grid starts with one table of mock rows per input it reads (columns come from the catalog, or from the warehouse for built tables and seeds) and one for the expected output. Cells are typed as numbers, booleans or `null` where they look like them. Writes `_<model>__unit_tests.yml` next to the model (dbt 1.8+); for incremental models you can also test the incremental run with `this` rows. Run it with `dbt test --select test_type:unit`. |

Templates that read other models (dimension, fact) use the parsed manifest, so parse the project
after creating a model that the next template builds on.

**Team templates.** A project admin can add the team's own templates (**+ Team template**). A team
template is SQL (and optional YAML) with `${name}`, `${from}` and `${key}` placeholders and a target
folder. Developers then see it in the same list.

API: `GET /api/projects/{id}/templates`, `POST /api/projects/{id}/scaffold/preview`,
`POST /api/projects/{id}/scaffold`, and `POST/PUT/DELETE` for team templates (admin).

## Business glossary

**Explore → Glossary** holds what the business means by each term: a definition, synonyms, a domain,
an owner, and links to the models, columns, sources and metrics that hold it.

- **Status.** Developers add and edit terms, which start as **draft**. A data steward or project admin **approves** or
  **deprecates** them. If a developer changes the name or definition of an approved term, it goes back
  to draft for re-approval.
- **Links** are checked against the project: a link to a model or column that doesn't exist is refused,
  and a link that disappears later is flagged "not in project". **Suggested links** list models,
  columns and metrics whose names match the term or a synonym (for example *Net revenue* → `net_revenue`).
- **Belongs with.** A term can be *part of*, *calculated from*, *replaced by* or *related to* another term: Net revenue is part
  of Revenue. Both terms show it. A chain that would lead back to itself is refused. In YAML:
  `related: [{term: Revenue, kind: part_of}]` (`calculated_from`, `replaced_by`, `related`).
- **Explore and data products.** Explore explains the terms behind the metrics and fields in use under **What these words
  mean**, and finds fields by their term. A data product lists the terms of its models, columns and metrics under
  **Words it uses**.
- **Catalog.** Each model's catalog page shows its linked terms under **Business terms**.
- **Keep it in git.** **Export YAML** downloads `glossary.yml`; **Import YAML** creates or updates terms
  by name. Imported terms marked `approved` stay approved only when someone who can approve imports them.

```yaml
glossary:
  - name: Revenue
    definition: Order value after discounts, before tax and shipping.
    domain: Finance
    owner: finance-data
    synonyms: [net sales]
    links:
      - unique_id: metric.retail_demo.revenue
      - unique_id: model.retail_demo.fct_orders
        column: net_revenue
```
