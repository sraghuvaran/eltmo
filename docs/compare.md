# Compare to Prod (Develop)

In Develop, open a model and press **Compare to Prod** (or the *Compare to Prod* tab). It compares the table
you built in your workspace with the same model in Production, before you open a PR:

* **Rows**: counts on both sides, and how many rows were added, removed or changed.
* **Columns**: added, removed or retyped columns.
* **Values**: rows are matched by the model's unique key (a `unique` test, or `unique_key`; pick another
  from the dropdown), with the changed values per column and a sample of old vs new values.
* **Profile**: nulls, distinct, min, max, mean per column, with differences highlighted, and top values
  of text columns (click a row).

Run the model first so your table is current. A model that is not in Production yet is reported as new.

## How it works

`backend/app/compare.py`, endpoints `GET /ide/compare/models` and `POST /ide/compare` (developer role; the
caller also needs at least Viewer on Production).

Each environment has its own database or file, so a join across them is usually impossible. Two modes:

* **same database** (two schemas on one connection): rows are joined in the warehouse (`impact.diff_model`,
  also used by PR checks);
* **separate databases**: each side is aggregated in place, and the rows are read ordered by key and matched
  in the app, up to 50,000 rows a side (`max_rows`, at most 200,000). Past that, only keys up to the last
  key both sides could read are compared, and the panel says so.

Values of sensitive columns (Governance tags) are hidden from people who may not see them.

## Why not embed Recce?

[Recce](https://github.com/DataRecce/recce) (Apache-2.0) has the same checks (schema, row count, profile,
top-k, value diff), and they were the model for this panel. It is not embedded: it runs its own server and
UI, reads a base and a current schema through one warehouse connection (so it cannot diff across
databases), and pulls in an LGPL dependency (see `docs/licensing.md`). The checks are written natively
on Eltmo's own connections, roles and masking instead.

Not built: histogram diff, query diff, showing this in PR checks (PR checks already have a data diff by
schema, see `docs/pr-checks.md`).
