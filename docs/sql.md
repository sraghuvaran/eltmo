# SQL page

Run ad-hoc, read-only queries against the environment you are viewing (Explore > SQL).

- **Environment**: queries use the target of the environment picked in the top bar, so Production
  shows production's database. You need the developer role in that environment; give someone the
  viewer role there to keep them out.
- **dbt aware**: `{{ ref() }}`, `{{ source() }}` and macros are compiled by dbt first (with the same
  autocomplete as the IDE). Plain SQL runs as written.
- **Read-only**: one statement, `SELECT`/`WITH` (or `DESCRIBE`/`SHOW`) only. DML, DDL, `SELECT INTO`,
  `COPY` and multiple statements are refused. PostgreSQL and DuckDB connections are also opened read-only.
- **Limits**: rows are capped (default 1,000; `ELTMO_SQL_MAX_ROWS`, default 10,000) and queries are
  stopped after `ELTMO_SQL_TIMEOUT` seconds (default 60). BigQuery has no cancel hook; set
  `maximum_bytes_billed` on its connection.
- **Audit**: every run (and refusal) is written to the audit log with the person, environment, SQL,
  row count and time. The History tab shows your own runs; admins see everyone's.
- **Saved queries**: private by default, or shared with the project. CSV export downloads the rows shown.
