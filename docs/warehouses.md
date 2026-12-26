# Warehouses

Eltmo connects to a warehouse in two ways:

- **dbt** runs against the target in `profiles.yml`, so it needs the dbt adapter (`dbt-postgres`, `dbt-duckdb`, `dbt-redshift`, `dbt-bigquery`, `dbt-snowflake`, `dbt-databricks`).
- **The app itself** opens a short read-only connection for the connection test, data previews in the catalog, and the Elementary observability page. It uses the same driver the dbt adapter installs.

Add targets from **Connections**. The form writes a standard `profiles.yml` output, so the same file works with the dbt CLI and CI. Secrets are masked in the app, and leaving a secret blank when editing keeps the stored one. `profiles.yml` files the app creates are readable by the server's user only. Any value can be `{{ env_var('NAME') }}` to keep secrets out of the file.

| Warehouse | dbt adapter | Sign-in | SQL dialect |
|---|---|---|---|
| PostgreSQL | `dbt-postgres` | user and password | postgres |
| DuckDB / MotherDuck | `dbt-duckdb` | local file, or `md:` with a token | duckdb |
| Amazon Redshift | `dbt-redshift` | user and password, or IAM | redshift |
| Google BigQuery | `dbt-bigquery` | OAuth (application default credentials) or a service account | bigquery |
| Snowflake | `dbt-snowflake` | password, key pair, or OAuth token | snowflake |
| Databricks | `dbt-databricks` | personal access token, or a service principal (OAuth) | databricks |

## Amazon Redshift

- **database**: host, port (5439), user, password, database and schema.
- **iam**: temporary credentials from AWS IAM for the database user. Give `cluster_id` for a provisioned cluster, or leave it empty for Redshift Serverless (the workgroup endpoint is the host). Credentials come from an AWS CLI profile (`iam_profile`), from access keys, or from the default AWS chain (environment variables, instance or task role).
- `ra3_node: true` lets RA3 clusters read sources in other databases.

## Google BigQuery

- **oauth**: uses the server's application default credentials: `gcloud auth application-default login` on a laptop, or the attached service account on GCP (Cloud Run, GKE, Compute Engine).
- **service-account**: path to a key file on the server.
- **service-account-json**: paste the key into the form. It is stored as `keyfile_json` in `profiles.yml`; prefer `oauth` or a key file in shared deployments.

`project` is the GCP project dbt builds in and `dataset` is the target schema. `location` must match your datasets (US, EU, or a region) because the Elementary page looks for its tables in that region's `INFORMATION_SCHEMA`. Set `execution_project` to bill queries to another project, and `maximum_bytes_billed` to cap the cost of any query, including the app's previews.

## Snowflake

- **Password** or **key pair** (`private_key_path`, a PKCS#8 file on the server, with an optional passphrase). When both are set the key is used. **oauth** takes a `token`. `externalbrowser` opens a browser on the server, so it only suits a developer running Eltmo locally, and dlt cannot use it.
- `account` is the account identifier (`xy12345.eu-west-1` or `myorg-myaccount`), `warehouse` is the virtual warehouse that runs queries, and `role` is optional. Give the connection used for browsing a read-only role: the app only sends read-only SQL, but the role is the real guard.
- Snowflake stores names dbt wrote without quotes in capitals. The app folds model names to capitals when it profiles, diffs or reads Elementary tables, and reads result column names in lower case. Projects that turn on dbt identifier quoting for mixed-case names are not handled yet.

## Databricks

- **Personal access token** (`token`), or a **service principal** (`client_id` and `client_secret`, OAuth machine to machine, needs the `databricks-sdk` package).
- `host` and `http_path` come from the SQL warehouse's connection details. `catalog` is the Unity Catalog catalog dbt builds in; relations are `catalog.schema.name`.
- Profiling samples with `random()` (Databricks has no `TABLESAMPLE SYSTEM`).

## dlt destinations

dlt loads into the same connection: PostgreSQL, DuckDB/MotherDuck, Redshift (password only), BigQuery, Snowflake (password, key pair or OAuth) and Databricks (token or service principal). Install the matching extra, such as `dlt[snowflake]` or `dlt[databricks]`.

## Testing status

Redshift, BigQuery, Snowflake and Databricks are tested with mocked drivers (arguments passed to the official drivers, translated SQL, forms, profiles.yml output). They have not been run against a real account.

## Column lineage and Elementary

Column lineage parses compiled SQL with [sqlglot](https://github.com/tobymao/sqlglot) in the warehouse's dialect, read from the manifest's adapter type. The Elementary queries are written once in PostgreSQL syntax and translated by sqlglot for each warehouse, so they use backtick identifiers and `STRING` on BigQuery, for example.

## Adding another warehouse

Each warehouse is one module in `backend/app/warehouses/`:

1. Subclass `Adapter` (see `base.py`) with `type` (the dbt adapter type), `label`, `dialect` (the sqlglot dialect), and `fields` for the form. Mark secrets with `secret=True`, and use `show_when` for fields that only apply to one sign-in method.
2. Implement `connect(out, project_path)` to return a DB-API connection from the rendered profile output. Set `param_style` to how the driver takes parameters (`format`, `qmark`, or `inline` when values should be written into the SQL as literals).
3. Override `version_sql`, `describe_version` and `tables_view` if the warehouse has no `version()` or no global `information_schema.tables`.
4. Register it in `warehouses/__init__.py` and add the dbt adapter to the Dockerfile.

The connection form, test button, data preview and Elementary page then work without other changes.
