# Health scores, performance advisor and cost

**Monitor → Health and cost** has three tabs. Everything on them is worked out from the
manifest and the node results Eltmo stores for every run, so it needs no extra warehouse
queries. Pick the last 7, 30 or 90 days at the top. With an environment selected in the top bar,
the page shows that environment's runs; otherwise it shows every run except pull request CI.

## Health scores

Every model gets a score out of 100, and a grade from it (A 90+, B 75+, C 60+, D 40+, F below):

| Part | Points | Full marks when |
| --- | --- | --- |
| Documentation | 20 | it has a description (10) and every column is described (10, pro rata) |
| Tests | 25 | it has any test (10), `unique` and `not_null` on one column or `unique_combination_of_columns` (10), and an enforced contract or a unit test (5) |
| Reliability | 25 | every build of it and every run of its tests in the window succeeded (pro rata) |
| Freshness | 15 | it built successfully in the last day (15), or the last week (8) |
| Ownership | 15 | it is in a group, or has `meta: {owner: ...}` |

Click a model to see what to fix. **By owner** averages the scores per group or owner, so each
team can see where it stands.

## Performance advisor

| Recommendation | When |
| --- | --- |
| Make it incremental | a table takes a minute or more to rebuild (median) |
| Got slower | its median this week is 50% higher than before, and at least 10 s |
| Materialize as a table | a view is read by 3 or more models that together take 30 s or more |
| Speed up a slow test | a test takes 30 s or more |
| Nothing downstream uses it | a table or incremental model that no model, exposure or semantic model reads, and that takes 5 s or more |

Recommendations are sorted by the money (or warehouse time) they would save in a month.

## Cost

* **BigQuery:** each query's bytes billed (from `adapter_response`) times the price per TiB
  (default 6.25, on-demand pricing).
* **Other warehouses:** time dbt spent on each model and test, times a cost per warehouse hour that
  an admin sets under **Change rates**. For example, for Snowflake use the warehouse size's credits
  per hour times your credit price. For Postgres, Redshift or DuckDB, use the instance's hourly price.

This counts only time spent running dbt nodes. A warehouse that is shared or always on costs
more than this shows. Use the numbers to compare models and to spot trends, not as an invoice.
The page shows the total, a daily chart, jobs versus development, the most expensive nodes, and a
monthly estimate based on the days that had runs.

API: `GET /api/projects/{id}/scorecards`, `/advisor` and `/cost` (each takes `?days=`), and
`PUT /api/projects/{id}/cost/settings` (`per_hour`, `per_tib`, `currency`; project admins only).
