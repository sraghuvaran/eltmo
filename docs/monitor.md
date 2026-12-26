# Monitor: open issues

**Monitor > Issues** answers "what is broken right now, and who has it?" for the environment you are in. Runs and Jobs explain one failure well; this page lists all of them in one place. Code: `backend/app/monitor.py`.

It measures nothing new. Each row is one model (or source, seed, snapshot, dlt pipeline, dashboard) whose own signals fail or warn, taken from [entity health](entity-health.md): latest build, tests, Elementary and dbt-expectations monitors, freshness, data contracts, profile drift and BI sync. A job whose latest run failed for a reason no model explains (bad connection, compile error, timeout) is a row of its own. When a model caused the failure, the model's row says which job hit it.

| Column | Where it comes from |
|---|---|
| What is wrong | the failing or warning signals, with their detail |
| Owner | `meta.owner` and `meta.team`, or the dbt group owner (governance ownership) |
| Failing for | a failing build: when its current streak of failed runs began. Otherwise: when Monitor first saw the issue. A failing job: the first failed run of its current streak |
| Affects | everything downstream in lineage, with the dashboards and exposures counted |
| Who has it | assignee, and who acknowledged it |

Models that fail only because something upstream fails are not listed. They are counted under **Affects** on the upstream issue.

**Acknowledge, assign, note.** Developers and admins can acknowledge an issue, assign it to someone who can work on the project (assigning also acknowledges it), reopen it and leave a note. Acknowledged issues stay on the page, dimmed. This is kept in `monitor_issues`.

**Clearing.** An issue disappears when the signal passes again, and shows under "Resolved in the last 7 days". If it comes back it starts again, unacknowledged and unassigned.

**Who sees what.** The list is the shared view of the environment. Issues are only recorded from the shared checkout and the environments, not from a developer's own workspace, so one person's half-finished branch does not open issues for the team. The worker also refreshes every project's list every five minutes.

API: `GET /api/projects/{id}/monitor`, `POST /api/projects/{id}/monitor/action` (`acknowledge`, `reopen`, `assign`, `note`), `GET /api/projects/{id}/monitor/people`.

## Incidents: severity, status, on-call, escalation

A failing issue is an incident: somebody has to act on it.

| | |
|---|---|
| **Severity** | SEV1 a failing issue that reaches a dashboard or exposure, SEV2 any other failing issue, SEV3 a warning. Anyone who can work on the project can override it (and set it back to automatic). |
| **Status** | Open, Investigating (acknowledged), Mitigated (a fix or workaround is in and you are still watching). The issue closes by itself when its signal passes. |
| **Timeline** | Every page, escalation, assignment, status change and note is kept per issue (last 14 days shown). |
| **Stats** | Mean time to acknowledge and to resolve over the issues that closed in the last 30 days. |

### On-call schedules

**Issues > On-call** (admins edit). A schedule is a rotation of people (each for N days from a start date), the alert channels to page, and how long to wait before escalating. A schedule can name the **teams** or **domains** it covers; the first match wins, and a schedule that names none covers everything else.

When a failing issue first opens, Eltmo pages the schedule's channels (event `incident_opened`) and assigns the issue to whoever is on call. That does not acknowledge it. If nobody acknowledges within the wait, it pages again (`incident_escalated`) and hands the issue to the next person in the rotation, once. When the issue clears, a resolve goes out (`incident_resolved`; PagerDuty and Opsgenie close the page). Channels can also just subscribe to those three events on the Alerts page, with or without a schedule. Warnings are listed but not paged.

Issues that were already open before this feature existed are never paged. A paged issue only counts from the shared view of an environment, not from a developer's own workspace.

### Schema changes from dlt

Each dlt load reports the schema it loaded. The pipeline's sync health compares each load with the one before, and now marks changes **breaking** (a column dropped or retyped, a table removed) or additive (new column or table).

* **Alerts** (`sync_schema_changed`) go out once per change, as a warning when something breaking is in it and info otherwise, and list the dbt models that read the table (matched on the source's table name, then followed downstream).
* **Policy** per pipeline in `ingest/pipelines.yml`: `schema_alerts: all` (default), `breaking` or `off`.
* **Issues**: a breaking change shows on this page as `<pipeline>: schema changed` (SEV3, with what it reaches downstream) for three days, unless the policy is off. Acknowledge it, or let it expire.

The check reads the load summaries Eltmo already keeps, so it needs no warehouse access and no Elementary.

### Missed quality targets

A quality target that is missed (see [Data quality](data-quality.md#quality-targets)) is an issue `Target missed: <title>`: a warning, or failing (and so paged) when the target is marked critical.

API: `GET/POST /api/projects/{id}/monitor/oncall`, `PUT/DELETE .../monitor/oncall/{schedule_id}`; `monitor/action` also takes `mitigate` and `severity` (`level`: sev1, sev2, sev3 or auto).

Not included yet: paging per person by phone or SMS (use PagerDuty or Opsgenie channels for that), and schema watching for tables Eltmo did not load itself.
