# Semantic Layer API

Eltmo queries your dbt semantic models and metrics with MetricFlow ([Explore](explore.md)), and exposes the
same queries over an API so BI tools, notebooks and scripts get the same numbers. Everything runs on
the connection of the environment being addressed, so Production metrics come from Production.

Reports use the same metrics directly, without the API: see [Reports](reports.md#metrics-defined-once-in-dbt).

## Authentication

Create an API token (your profile > API tokens) and send `Authorization: Bearer dkln_…`. Viewers can
query; nothing else is opened to them. With auth off (single-user mode) no token is needed.

## Endpoints (`/api/projects/{id}/sl/…`)

| Call | Purpose |
|---|---|
| `GET metrics` | Metrics, their types and the dimensions each can be grouped by, plus dbt saved queries. |
| `GET query?metrics=a,b&group_by=order__status&grain=month&filter=order__status:!=:returned&start=&end=&order=&limit=&format=csv` | Query as a URL. `format` is `json` (default), `records` or `csv`. `compile=true` returns the SQL without running it. |
| `POST query` | The same as JSON: `{"metrics": [...], "group_by": [...], "grain": "month", "filters": [{"dimension","op","value"}], "format": "records"}`. |
| `POST sql` | dbt Semantic Layer syntax: `{"sql": "select * from {{ semantic_layer.query(metrics=['revenue'], group_by=[TimeDimension('metric_time','month'), Dimension('order__status')], where=\"{{ Dimension('order__status') }} = 'paid'\", order_by=[-TimeDimension('metric_time','month')], limit=100) }}"}`. `select a, b` and trailing `order by`/`limit` are honoured. |
| `GET dimension-values?metric=&dimension=` | Distinct values, for filter pickers. |
| `GET connect` | Copy-ready URLs and snippets for Power BI, Excel, Python and curl. |

Select the environment with the numeric environment id in the `X-Eltmo-Environment` header (see
docs/deploy.md); without it you query the main branch.

## Safety

No raw SQL is accepted. A SQL request must be a `semantic_layer.query(...)` call with literal arguments;
`where` may only join conditions on `Dimension/TimeDimension/Entity` references with `AND`. These become
the structured filters the explorer uses, so values are quoted and names validated. CSV cells that
start with `= + - @` are prefixed with `'` so spreadsheets do not run them. Sensitive columns are masked for people who
may not see them, as on the SQL page.

## What is not offered

- **JDBC / Arrow Flight SQL** (what dbt Cloud's Semantic Layer speaks): not implemented. It would need
  a Flight SQL server process plus a driver story per BI tool; the URL/CSV and `POST sql` endpoints cover
  Power BI, Excel, Python and Tableau (via script or web data connector) today. It can be added as a
  separate port later on top of `semantic_api.parse_sql`.
- GraphQL is not offered either.
- Results are capped at 5,000 rows per call.
