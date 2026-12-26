# Alerts, SLAs and telemetry

## Alert channels

On **Monitor → Alerts and SLAs**, a project admin adds the places pages go:

| Channel | What you need | What it does |
| --- | --- | --- |
| **Slack** | An [incoming webhook](https://api.slack.com/messaging/webhooks) URL for a channel | Posts a message with the summary, facts and an **Open in Eltmo** button |
| **Microsoft Teams** | The URL of a Workflows webhook ("Post to a channel when a webhook request is received") | Posts an Adaptive Card with the summary, facts and an **Open in Eltmo** button |
| **PagerDuty** | The integration (routing) key of an **Events API v2** integration on a PagerDuty service | Triggers an incident, and resolves it with the same dedup key when the problem clears |
| **Opsgenie** | An API integration key, region (US or EU) and priority | Creates an alert with an alias, and closes it by that alias when the problem clears |
| **Email** | A mail server, set by an admin under **Settings → Email** (below) | Sends `[ALERT]` and `[RESOLVED]` emails |
| **Webhook** | An `https://` URL (Slack and Teams incoming webhooks work) | Posts JSON with `text`, `status`, `summary`, `details` and `url` |

Webhook URLs and keys are stored encrypted, or can be a vault reference such as `${vault:secret/data/pagerduty#key}`
(see [secrets.md](secrets.md)). **Send test** sends a test alert and resolves it straight away.

## What each channel hears

Every channel has an **Always send this channel** list. Tick the events and the channel gets them for
the whole project, with no need to pick it on each job, SLA or contract:

| Event | When |
| --- | --- |
| A job run fails | Any job; the next success resolves it |
| Data quality tests fail | A job's `dbt test` or `build` has failing tests; lists them with the failing row count, and resolves when they pass again |
| A data contract is breached | Same as the contract's own channels |
| A published contract changes | Chat and email channels only, never a pager |
| An SLA is breached | Any SLA, on top of the channels the SLA names |

Channels a job, SLA or contract names explicitly still get theirs too (nobody is sent the same
alert twice). **Recent alerts** shows the event of each message.

## Job failures

On a job, under **If something goes wrong**, tick the channels to page when it fails. Each
failed run pages them; the next successful run resolves the page. The older per-job Slack
webhook still works alongside.

## SLAs

An SLA watches one thing in an environment (usually Production):

* **Model freshness**: the model (or snapshot or seed) must have built successfully within N
  minutes. Give the model name (`customers`) or its unique id.
* **Source freshness**: the newest row of a source must be younger than N minutes. It reads
  `max_loaded_at` from the environment's latest `dbt source freshness` results, so add a
  `source freshness` step to the environment's job. Give it as `source_name.table_name`.
* **Job finishes by**: a job must succeed by HH:MM each day, in a time zone.

The leader app server checks every SLA once a minute (`ELTMO_SLA_CHECK_SECONDS` changes
that). When one is breached, its channels are paged once; when it recovers, the page is
resolved. **Check now** re-checks one immediately. Every page, resolution and failed delivery
is listed under **Recent alerts**.

## Email settings

An admin enters the mail server under **Settings → Email** and sends a test email from there. Without anything saved
there, these variables count:

| Variable | Default |
| --- | --- |
| `ELTMO_SMTP_HOST` | (none: email channels are off) |
| `ELTMO_SMTP_PORT` | `587` (STARTTLS); `465` uses TLS from the start |
| `ELTMO_SMTP_USER` / `ELTMO_SMTP_PASSWORD` | no login (the password can be a vault reference) |
| `ELTMO_SMTP_FROM` | `eltmo@localhost` |
| `ELTMO_SMTP_STARTTLS` | `on` |

`ELTMO_PAGERDUTY_URL` and `ELTMO_OPSGENIE_URL` override the API addresses (for a proxy or
a test server).

## Telemetry (OpenTelemetry)

Set `OTEL_EXPORTER_OTLP_ENDPOINT` (for example `http://otel-collector:4318`) and Eltmo sends
**metrics and logs over OTLP/HTTP** to any OpenTelemetry collector, and from there to
Prometheus, Grafana, Datadog, Honeycomb, New Relic and so on. The standard `OTEL_*` variables
work: `OTEL_EXPORTER_OTLP_HEADERS` for an API key, `OTEL_SERVICE_NAME` (default `eltmo`),
`OTEL_RESOURCE_ATTRIBUTES`, `OTEL_METRIC_EXPORT_INTERVAL`. `ELTMO_OTEL_LOGS=off` sends
metrics only.

| Metric | Type | Attributes |
| --- | --- | --- |
| `eltmo.http.requests`, `eltmo.http.duration` | counter, histogram (s) | method, route, status |
| `eltmo.dbt.runs`, `eltmo.dbt.run.duration` | counter, histogram (s) | command, status, source (ide, job, ci), project |
| `eltmo.job.runs`, `eltmo.job.run.duration` | counter, histogram (s) | job, environment, status |
| `eltmo.alerts` | counter | action (trigger, resolve) |
| `eltmo.sla.breaches` | counter | kind |
| `eltmo.queue.depth` | gauge | pool |

The names start with `ELTMO_METRICS_PREFIX`. The install files for new installs set it to `eltmo`, as shown
here. Without it they start with `datakiln`, the app's earlier name, so existing dashboards and alert rules
keep working; the default `OTEL_SERVICE_NAME` follows it too.

Without a collector, the same metrics are at **`/api/metrics`** in Prometheus text format. A
signed-in admin can open it; for a Prometheus scraper set `ELTMO_METRICS_TOKEN` and scrape
with `Authorization: Bearer <token>`.

**Structured logs:** `ELTMO_LOG_FORMAT=json` writes one JSON object per line to stderr
(time, level, logger, message, instance, and fields such as `job`, `job_status`,
`duration_s`), ready for Loki, CloudWatch or any log shipper.


## Incident, schema and target events

`incident_opened`, `incident_escalated` and `incident_resolved` come from failing issues on the Issues page (with or without an on-call schedule: see [monitor.md](monitor.md#incidents-severity-status-on-call-escalation)). `target_missed` fires when a quality target that was met is now missed ([data-quality.md](data-quality.md#quality-targets)). `sync_schema_changed` now says which changes are breaking and which dbt models read the table.
