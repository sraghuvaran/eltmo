"""Google BigQuery (dbt-bigquery).

Sign-in methods, the same as dbt-bigquery:
- ``oauth``: Application Default Credentials (``gcloud auth application-default login``,
  or the attached service account on GCP).
- ``service-account``: a service account key file on the server.
- ``service-account-json``: a service account key pasted into the form; it is stored in
  profiles.yml as ``keyfile_json``.

BigQuery has no schemas in the PostgreSQL sense: dbt's ``dataset`` is the schema and the
GCP project is the database.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import Adapter, Field, WarehouseError, missing_driver, resolve_path

SCOPES = (
    "https://www.googleapis.com/auth/bigquery",
    "https://www.googleapis.com/auth/cloud-platform",
    "https://www.googleapis.com/auth/drive",
)
KEYFILE = {"method": ["service-account"]}
KEYFILE_JSON = {"method": ["service-account-json"]}


class BigQueryAdapter(Adapter):
    def __init__(self) -> None:
        super().__init__(
            type="bigquery", label="Google BigQuery", dialect="bigquery", param_style="inline",
            version_sql="select session_user()", driver_package="dbt-bigquery",
            fields=[
                Field("method", "select", required=True, default="oauth",
                      options=["oauth", "service-account", "service-account-json"], label="authentication",
                      help="oauth uses the server's Google credentials (gcloud auth application-default login)."),
                Field("project", required=True, label="GCP project", help="The project dbt builds models in."),
                Field("dataset", required=True, help="The dataset (schema) for this target, such as dbt_dev."),
                Field("location", default="US", help="Dataset location, such as US, EU or us-central1."),
                Field("keyfile", show_when=KEYFILE, required=True, label="key file path",
                      help="Path to the service account JSON key on the server."),
                Field("keyfile_json", "json", show_when=KEYFILE_JSON, required=True, secret=True,
                      label="service account key (JSON)",
                      help="Paste the whole key file. It is stored in profiles.yml, so keep that file private."),
                Field("execution_project", label="billing project",
                      help="Run queries and bill them in another project. Defaults to the GCP project."),
                Field("threads", "number", default=4),
                Field("job_execution_timeout_seconds", "number", default=300, label="job timeout (seconds)"),
                Field("maximum_bytes_billed", "number",
                      help="Fail any query that would bill more bytes than this, including previews."),
                Field("priority", "select", options=["interactive", "batch"], default="interactive"),
            ],
        )

    def validate(self, out: dict[str, Any]) -> None:
        key = out.get("keyfile_json")
        if isinstance(key, dict):
            missing = [k for k in ("client_email", "private_key") if not key.get(k)]
            if missing:
                raise WarehouseError(f"The service account key is missing {', '.join(missing)}")

    def credentials(self, out: dict[str, Any], project_path: Path) -> Any:
        method = out.get("method") or "oauth"
        try:
            if method == "service-account":
                from google.oauth2 import service_account

                return service_account.Credentials.from_service_account_file(
                    resolve_path(str(out.get("keyfile") or ""), project_path), scopes=SCOPES)
            if method == "service-account-json":
                from google.oauth2 import service_account

                info = out.get("keyfile_json")
                if not isinstance(info, dict):
                    raise WarehouseError("keyfile_json must be the service account key as a mapping")
                return service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
            if method == "oauth":
                import google.auth

                creds, _ = google.auth.default(scopes=SCOPES)
                return creds
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        raise WarehouseError(f"Sign-in method {method!r} is not supported here; use oauth or a service account")

    def connect(self, out: dict[str, Any], project_path: Path) -> Any:
        try:
            from google.cloud import bigquery
            from google.cloud.bigquery import dbapi
        except ImportError as exc:
            raise missing_driver(self, exc) from exc
        job_config = bigquery.QueryJobConfig(use_legacy_sql=False)
        if out.get("maximum_bytes_billed"):
            job_config.maximum_bytes_billed = int(out["maximum_bytes_billed"])
        if out.get("priority") == "batch":
            job_config.priority = bigquery.QueryPriority.BATCH
        client = bigquery.Client(
            project=out.get("execution_project") or out.get("project"),
            credentials=self.credentials(out, project_path),
            location=out.get("location") or None,
            default_query_job_config=job_config,
        )
        return dbapi.connect(client=client)

    def columns_view(self, out: dict[str, Any], schema: str) -> str:
        project = str(out.get("project") or "").replace('"', "")
        return f'"{project}"."{schema.replace(chr(34), "")}"."INFORMATION_SCHEMA"."COLUMNS"'

    def describe_version(self, value: Any, out: dict[str, Any]) -> str:
        return f"BigQuery project {out.get('project')} as {value}"

    def usage_log_sql(self, out: dict[str, Any], days: int) -> str | None:
        location = str(out.get("location") or "US").lower()
        return ("select query as query_text, user_email as user_name, creation_time as start_time "
                f"from `region-{location}`.INFORMATION_SCHEMA.JOBS_BY_PROJECT where job_type = 'QUERY' "
                f"and statement_type = 'SELECT' and error_result is null "
                f"and creation_time >= timestamp_sub(current_timestamp(), interval {int(days)} day) "
                "order by creation_time limit 50000")

    def tables_view(self, out: dict[str, Any]) -> str:
        # Region-wide view: every dataset in the project, in the target's location.
        location = str(out.get("location") or "US").lower()
        project = str(out.get("project") or "").replace('"', "")
        return f'"{project}"."region-{location}"."INFORMATION_SCHEMA"."TABLES"'
