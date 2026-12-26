"""Persistence for projects, runs, users, jobs and the audit log (SQLite or PostgreSQL)."""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from . import db, runlogs

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    git_url TEXT,
    git_branch TEXT,
    executable TEXT NOT NULL DEFAULT 'dbt',
    profiles_dir TEXT,
    target TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    command TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'app',
    invocation_id TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    elapsed REAL,
    exit_code INTEGER,
    log TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS run_nodes (
    run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    unique_id TEXT NOT NULL,
    resource_type TEXT,
    status TEXT,
    execution_time REAL,
    message TEXT,
    failures INTEGER,
    rows_affected INTEGER,
    started_at TEXT,
    completed_at TEXT
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    name TEXT,
    email TEXT,
    role TEXT NOT NULL DEFAULT 'viewer',
    password_hash TEXT,
    provider TEXT NOT NULL DEFAULT 'local',
    subject TEXT,
    github_login TEXT,
    github_token TEXT,
    disabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    expires_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    user_id INTEGER,
    username TEXT,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    status INTEGER,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    description TEXT,
    steps TEXT NOT NULL DEFAULT '[]',
    target TEXT,
    schedule TEXT,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    depends_on TEXT NOT NULL DEFAULT '[]',
    retries INTEGER NOT NULL DEFAULT 0,
    retry_delay INTEGER NOT NULL DEFAULT 60,
    timeout_minutes INTEGER,
    notify_url TEXT,
    notify_on TEXT NOT NULL DEFAULT 'failure',
    enabled INTEGER NOT NULL DEFAULT 1,
    pull_first INTEGER NOT NULL DEFAULT 1,
    created_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    next_run_at TEXT
);
CREATE TABLE IF NOT EXISTS job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    trigger TEXT NOT NULL,
    triggered_by TEXT,
    upstream_job_run_id INTEGER,
    attempt INTEGER NOT NULL DEFAULT 1,
    queued_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    elapsed REAL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS environments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'production',
    branch TEXT,
    target TEXT,
    threads INTEGER,
    dbt_vars TEXT,
    env_vars TEXT NOT NULL DEFAULT '[]',
    defer_env_id INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, name)
);
CREATE TABLE IF NOT EXISTS dev_credentials (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    fields TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, project_id)
);
CREATE TABLE IF NOT EXISTS env_credentials (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    env_id INTEGER NOT NULL REFERENCES environments(id) ON DELETE CASCADE,
    fields TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, env_id)
);
CREATE TABLE IF NOT EXISTS dev_vars (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    dbt_vars TEXT,
    env_vars TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, project_id)
);
CREATE TABLE IF NOT EXISTS ci_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    pr_number INTEGER,
    title TEXT,
    head_ref TEXT NOT NULL,
    head_sha TEXT,
    base_ref TEXT,
    author TEXT,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    schema_name TEXT,
    compare_env TEXT,
    run_ids TEXT NOT NULL DEFAULT '[]',
    impact TEXT,
    data_diff TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS metric_explorations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    spec TEXT NOT NULL,
    created_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teams (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS team_members (
    team_id INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (team_id, user_id)
);
CREATE TABLE IF NOT EXISTS grants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment_id INTEGER,
    principal TEXT NOT NULL,
    principal_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    created_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_run_id INTEGER NOT NULL REFERENCES job_runs(id) ON DELETE CASCADE,
    user_id INTEGER,
    username TEXT,
    decision TEXT NOT NULL,
    comment TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment_id INTEGER NOT NULL,
    job_id INTEGER,
    job_run_id INTEGER,
    job_name TEXT,
    status TEXT NOT NULL,
    branch TEXT,
    commit_sha TEXT,
    commit_message TEXT,
    previous_sha TEXT,
    commits TEXT NOT NULL DEFAULT '[]',
    files TEXT NOT NULL DEFAULT '[]',
    triggered_by TEXT,
    approved_by TEXT NOT NULL DEFAULT '[]',
    started_at TEXT,
    finished_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment_id INTEGER NOT NULL,
    from_sha TEXT,
    to_sha TEXT NOT NULL,
    released_at TEXT NOT NULL,
    title TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    data TEXT NOT NULL DEFAULT '{}',
    edited INTEGER NOT NULL DEFAULT 0,
    edited_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_releases_env ON releases(environment_id, released_at DESC);
CREATE TABLE IF NOT EXISTS runners (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'remote',
    pools TEXT NOT NULL DEFAULT '["default"]',
    host TEXT,
    version TEXT,
    capacity INTEGER NOT NULL DEFAULT 4,
    running INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    last_seen TEXT NOT NULL,
    disabled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS run_queue (
    run_id INTEGER PRIMARY KEY,
    pool TEXT NOT NULL DEFAULT 'default',
    status TEXT NOT NULL DEFAULT 'queued',
    payload TEXT,
    runner_id INTEGER,
    queued_at TEXT NOT NULL,
    claimed_at TEXT,
    cancel_requested INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS rate_counters (
    key TEXT NOT NULL,
    win INTEGER NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (key, win)
);
CREATE TABLE IF NOT EXISTS leases (
    name TEXT PRIMARY KEY,
    holder TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS backups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file TEXT NOT NULL,
    kind TEXT NOT NULL,
    bytes INTEGER,
    status TEXT NOT NULL,
    error TEXT,
    started_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS secrets (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bi_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    sync_minutes INTEGER NOT NULL DEFAULT 0,
    last_sync_at TEXT,
    last_status TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bi_dashboards (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id INTEGER NOT NULL REFERENCES bi_connections(id) ON DELETE CASCADE,
    project_id INTEGER NOT NULL,
    external_id TEXT NOT NULL,
    name TEXT NOT NULL,
    url TEXT,
    owner TEXT,
    folder TEXT,
    description TEXT,
    kind TEXT NOT NULL DEFAULT 'dashboard',
    granularity TEXT NOT NULL DEFAULT 'column',
    charts TEXT NOT NULL DEFAULT '[]',
    synced_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alert_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    kind TEXT NOT NULL,
    config TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment_id INTEGER,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    max_age_minutes INTEGER,
    deadline TEXT,
    timezone TEXT NOT NULL DEFAULT 'UTC',
    channel_ids TEXT NOT NULL DEFAULT '[]',
    enabled INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'unknown',
    detail TEXT,
    checked_at TEXT,
    changed_at TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alert_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    sla_id INTEGER,
    job_run_id INTEGER,
    channel_id INTEGER,
    alert_key TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alert_events_project ON alert_events(project_id, id DESC);
CREATE TABLE IF NOT EXISTS model_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    label TEXT NOT NULL,
    description TEXT,
    sql TEXT NOT NULL,
    folder TEXT,
    prefix TEXT,
    materialized TEXT NOT NULL DEFAULT 'view',
    test_key INTEGER NOT NULL DEFAULT 1,
    created_by TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata_overrides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT NOT NULL DEFAULT '',
    updated_by TEXT,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, kind, key, field)
);
CREATE TABLE IF NOT EXISTS glossary_terms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    definition TEXT NOT NULL DEFAULT '',
    synonyms TEXT NOT NULL DEFAULT '[]',
    owner TEXT,
    domain TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    links TEXT NOT NULL DEFAULT '[]',
    created_by TEXT,
    updated_by TEXT,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_glossary_project ON glossary_terms(project_id, name);
CREATE TABLE IF NOT EXISTS saved_queries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    sql TEXT NOT NULL,
    shared INTEGER NOT NULL DEFAULT 0,
    owner TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_saved_queries_project ON saved_queries(project_id, name);
CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    unique_id TEXT NOT NULL,
    relation TEXT,
    environment TEXT,
    profiled_at TEXT NOT NULL,
    row_count BIGINT,
    sample_rows BIGINT,
    sampled INTEGER NOT NULL DEFAULT 0,
    elapsed REAL,
    columns TEXT NOT NULL DEFAULT '[]',
    triggered_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_profiles_node ON profiles(project_id, unique_id, id DESC);
CREATE TABLE IF NOT EXISTS profile_state (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment TEXT NOT NULL,
    unique_id TEXT NOT NULL,
    state TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (project_id, environment, unique_id)
);
CREATE TABLE IF NOT EXISTS quality_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    score REAL NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    UNIQUE (project_id, day)
);
CREATE TABLE IF NOT EXISTS health_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment TEXT NOT NULL DEFAULT '',
    day TEXT NOT NULL,
    counts TEXT NOT NULL DEFAULT '{}',
    entities TEXT NOT NULL DEFAULT '{}',
    UNIQUE (project_id, environment, day)
);
CREATE TABLE IF NOT EXISTS monitor_issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment TEXT NOT NULL DEFAULT '',
    key TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    resolved_at TEXT,
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    assignee TEXT,
    assigned_by TEXT,
    note TEXT,
    UNIQUE (project_id, environment, key)
);
CREATE TABLE IF NOT EXISTS monitor_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment TEXT NOT NULL DEFAULT '',
    key TEXT NOT NULL,
    at TEXT NOT NULL,
    actor TEXT,
    kind TEXT NOT NULL,
    text TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_monitor_events_key ON monitor_events(project_id, environment, key);
CREATE TABLE IF NOT EXISTS oncall_schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    match TEXT NOT NULL DEFAULT '{}',
    members TEXT NOT NULL DEFAULT '[]',
    rotation_days INTEGER NOT NULL DEFAULT 7,
    start_date TEXT NOT NULL,
    escalate_minutes INTEGER NOT NULL DEFAULT 60,
    channel_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS target_days (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL,
    day TEXT NOT NULL,
    status TEXT NOT NULL,
    met INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, environment, target, day)
);
CREATE TABLE IF NOT EXISTS contract_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    contract TEXT NOT NULL,
    version TEXT,
    environment TEXT,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '{}',
    results TEXT NOT NULL DEFAULT '[]',
    trigger_name TEXT,
    checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contract_checks ON contract_checks(project_id, contract, id DESC);
CREATE TABLE IF NOT EXISTS contract_consumers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    contract TEXT NOT NULL,
    consumer TEXT NOT NULL,
    team TEXT,
    contact TEXT,
    kind TEXT NOT NULL DEFAULT 'team',
    uses TEXT NOT NULL DEFAULT '[]',
    version_pin TEXT,
    acknowledged_version TEXT,
    note TEXT,
    created_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (project_id, contract, consumer)
);
CREATE TABLE IF NOT EXISTS contract_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    contract TEXT NOT NULL,
    version TEXT NOT NULL,
    content TEXT NOT NULL,
    change_summary TEXT,
    saved_by TEXT,
    saved_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contract_versions ON contract_versions(project_id, contract, id DESC);
CREATE TABLE IF NOT EXISTS usage_daily (
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    environment TEXT NOT NULL DEFAULT '',
    uid TEXT NOT NULL,
    day TEXT NOT NULL,
    source TEXT NOT NULL,
    username TEXT NOT NULL DEFAULT '',
    queries INTEGER NOT NULL DEFAULT 0,
    last_at TEXT,
    PRIMARY KEY (project_id, environment, uid, day, source, username)
);
CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_daily(project_id, environment, day);
CREATE TABLE IF NOT EXISTS deprecations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    uid TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'announced',
    remove_after TEXT,
    replaced_by TEXT,
    reason TEXT,
    announced_by TEXT,
    announced_at TEXT NOT NULL,
    notified TEXT NOT NULL DEFAULT '[]',
    acks TEXT NOT NULL DEFAULT '[]',
    closed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_deprecations ON deprecations(project_id, status);
CREATE INDEX IF NOT EXISTS idx_run_queue_status ON run_queue(status, pool);
CREATE INDEX IF NOT EXISTS idx_grants_project ON grants(project_id);
CREATE INDEX IF NOT EXISTS idx_approvals_run ON approvals(job_run_id);
CREATE INDEX IF NOT EXISTS idx_deployments_env ON deployments(environment_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_ci_runs_project ON ci_runs(project_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_project ON runs(project_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_run_nodes_run ON run_nodes(run_id);
CREATE INDEX IF NOT EXISTS idx_run_nodes_uid ON run_nodes(unique_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_invocation ON runs(project_id, invocation_id)
    WHERE invocation_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_job_runs_job ON job_runs(job_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(id DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
"""

# Indexes for the hot list/filter/poll queries and the retention purges. Safe to run on every start.
_INDEXES = """
-- run history lists: per project and workspace, newest first (the workspace filter is COALESCE(workspace, 'main'))
CREATE INDEX IF NOT EXISTS idx_runs_project_ws ON runs(project_id, (COALESCE(workspace, 'main')), id DESC);
CREATE INDEX IF NOT EXISTS idx_runs_project_started ON runs(project_id, started_at);
CREATE INDEX IF NOT EXISTS idx_runs_active ON runs(project_id) WHERE status IN ('running', 'queued');
CREATE INDEX IF NOT EXISTS idx_runs_finished ON runs(finished_at);
-- node history and "latest status per node" read by unique_id, newest run first
CREATE INDEX IF NOT EXISTS idx_run_nodes_uid_run ON run_nodes(unique_id, run_id);
CREATE INDEX IF NOT EXISTS idx_run_nodes_run_status ON run_nodes(run_id, status);
DROP INDEX IF EXISTS idx_run_nodes_uid;
CREATE INDEX IF NOT EXISTS idx_job_runs_project ON job_runs(project_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_job_runs_active ON job_runs(job_id) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS idx_job_runs_finished ON job_runs(finished_at);
CREATE INDEX IF NOT EXISTS idx_jobs_project ON jobs(project_id, name);
CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(next_run_at) WHERE enabled = 1 AND schedule IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_audit_path ON audit_log(path, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(username, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_when ON audit_log(at);
CREATE INDEX IF NOT EXISTS idx_deployments_project ON deployments(project_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_deployments_finished ON deployments(finished_at);
CREATE INDEX IF NOT EXISTS idx_alert_events_key ON alert_events(project_id, alert_key, id DESC);
CREATE INDEX IF NOT EXISTS idx_alert_events_at ON alert_events(at);
CREATE INDEX IF NOT EXISTS idx_ci_runs_created ON ci_runs(created_at);
CREATE INDEX IF NOT EXISTS idx_profiles_env ON profiles(project_id, environment, unique_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_expires ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_api_tokens_user ON api_tokens(user_id);
CREATE INDEX IF NOT EXISTS idx_team_members_user ON team_members(user_id);
CREATE INDEX IF NOT EXISTS idx_grants_principal ON grants(principal, principal_id);
-- old runs whose log text still sits in the database, waiting to be moved to files
CREATE INDEX IF NOT EXISTS idx_runs_legacy_log ON runs(id) WHERE log_ref IS NULL AND log <> '';
CREATE INDEX IF NOT EXISTS idx_health_project_day ON health_snapshots(project_id, environment, day);
"""

# columns added after the first release, for databases created before them
_MIGRATIONS = [
    ("monitor_issues", "status", "TEXT"),
    ("monitor_issues", "severity_override", "TEXT"),
    ("monitor_issues", "opened_at", "TEXT"),
    ("monitor_issues", "notified_at", "TEXT"),
    ("monitor_issues", "escalated_at", "TEXT"),
    ("monitor_issues", "oncall", "TEXT"),
    ("monitor_issues", "schedule_id", "INTEGER"),
    ("users", "dev_mode", "INTEGER NOT NULL DEFAULT 1"),
    ("run_nodes", "bytes_processed", "BIGINT"),
    ("run_nodes", "bytes_billed", "BIGINT"),
    ("run_nodes", "slot_ms", "BIGINT"),
    ("runs", "user_id", "INTEGER"),
    ("runs", "username", "TEXT"),
    ("runs", "workspace", "TEXT"),
    ("runs", "job_run_id", "INTEGER"),
    ("runs", "git_branch", "TEXT"),
    ("jobs", "environment_id", "INTEGER"),
    ("job_runs", "environment_id", "INTEGER"),
    ("job_runs", "commit_sha", "TEXT"),
    ("job_runs", "commit_message", "TEXT"),
    ("projects", "restricted", "INTEGER NOT NULL DEFAULT 0"),
    ("grants", "source", "TEXT"),
    ("environments", "approval", "TEXT NOT NULL DEFAULT 'none'"),
    ("environments", "approvers", "TEXT NOT NULL DEFAULT '[]'"),
    ("environments", "approvals_needed", "INTEGER NOT NULL DEFAULT 1"),
    ("environments", "sort_order", "INTEGER NOT NULL DEFAULT 0"),
    ("environments", "merge_role", "TEXT"),
    ("environments", "runner_pool", "TEXT"),
    ("environments", "develop_run", "TEXT"),
    ("job_runs", "instance", "TEXT"),
    ("jobs", "alert_channel_ids", "TEXT NOT NULL DEFAULT '[]'"),
    ("jobs", "env_vars", "TEXT NOT NULL DEFAULT '[]'"),
    ("users", "sso_groups", "TEXT"),
    ("users", "role_source", "TEXT"),
    ("api_tokens", "role_cap", "TEXT"),
    ("api_tokens", "project_ids", "TEXT"),
    ("backups", "sha256", "TEXT"),
    ("backups", "verified_at", "TEXT"),
    ("backups", "verify_status", "TEXT"),
    ("backups", "verify_detail", "TEXT"),
    ("backups", "upload_status", "TEXT"),
    ("backups", "uploaded_at", "TEXT"),
    ("alert_events", "event", "TEXT"),
    ("environments", "auto_deploy", "INTEGER NOT NULL DEFAULT 1"),
    ("environments", "seen_sha", "TEXT"),
    ("jobs", "kind", "TEXT NOT NULL DEFAULT 'job'"),
    ("jobs", "environment_ids", "TEXT NOT NULL DEFAULT '[]'"),
    ("jobs", "run_on_change", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "deps_first", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "source", "TEXT"),
    ("jobs", "source_file", "TEXT"),
    ("jobs", "profile_after", "INTEGER NOT NULL DEFAULT 0"),
    ("jobs", "data_triggers", "TEXT NOT NULL DEFAULT '[]'"),
    ("jobs", "min_gap_minutes", "INTEGER NOT NULL DEFAULT 5"),
    ("jobs", "publish_mode", "TEXT NOT NULL DEFAULT 'direct'"),
    ("job_runs", "publish_note", "TEXT"),
    ("runs", "log_ref", "TEXT"),
    ("profiles", "mode", "TEXT"),
    ("profiles", "details", "TEXT"),
]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ago(days: int = 0, seconds: int = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days, seconds=seconds)).isoformat(timespec="seconds")


@contextmanager
def connect() -> Iterator[db.Conn]:
    with db.get().connect() as conn:
        yield conn


def apply_baseline(conn: db.Conn) -> None:
    """Migration 1 (see migrations.py): everything the app database held up to 0.3.0. It is safe to run
    on a database that already has some or all of it. _SCHEMA and _MIGRATIONS are frozen: new changes are
    numbered migrations in migrations.py, never additions here."""
    conn.script(_SCHEMA)
    for table, column, ddl in _MIGRATIONS:
        conn.add_column(table, column, ddl)
    conn.script(_INDEXES)  # after the migrations: some index columns were added later
    # dbt Fusion support was removed: move any project still set to it back to dbt Core.
    conn.execute("UPDATE projects SET executable = 'dbt' WHERE executable != 'dbt'")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_job_run ON runs(job_run_id)")
    # merges no longer run anything: the old built-in "Deploy to <env>" jobs become ordinary jobs,
    # switched off, that an admin can turn on (they rebuild what changed when the branch moves)
    conn.execute(
        "UPDATE jobs SET kind = 'job', name = 'Build on merge: ' || substr(name, 11), enabled = 0, run_on_change = 1, "
        "steps = ?, next_run_at = NULL WHERE kind = 'deploy'",
        (json.dumps([{"command": "deps", "full_refresh": False},
                     {"command": "build", "changed_only": True, "full_refresh": False}]),))
    # job runs no longer wait for a sign-off (the review is on the pull request): clear the settings,
    # and close any run still waiting, so it can simply be run again
    conn.execute("UPDATE environments SET approval = 'none', approvers = '[]', approvals_needed = 1 "
                 "WHERE approval != 'none' OR approvers != '[]'")
    conn.execute("UPDATE job_runs SET status = 'cancelled', finished_at = ?, error = ? WHERE status = 'awaiting_approval'",
                 (now(), "Job runs no longer wait for approval. Run the job again."))


def init(migrate: bool = True) -> None:
    """Bring the app database up to date (numbered migrations, with a backup first when it is not new).
    Runners pass migrate=False: they wait for the web app to have done it."""
    from . import migrations

    if migrate:
        migrations.run()
    else:
        migrations.wait_until_ready()


def _rows(cur: Any) -> list[dict[str, Any]]:
    return [dict(r) for r in cur.fetchall()]


def _one(cur: Any) -> dict[str, Any] | None:
    row = cur.fetchone()
    return dict(row) if row else None


# ---- projects -------------------------------------------------------------

def list_projects() -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM projects ORDER BY name"))


def get_project(project_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return dict(row) if row else None


def create_project(**fields: Any) -> dict[str, Any]:
    fields["created_at"] = now()
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with connect() as conn:
        project_id = conn.insert(f"INSERT INTO projects ({cols}) VALUES ({marks})", tuple(fields.values()))
    return get_project(project_id)  # type: ignore[return-value]


_PROJECT_EDITABLE = {"name", "executable", "profiles_dir", "target", "git_branch", "restricted"}


def update_project(project_id: int, **fields: Any) -> dict[str, Any] | None:
    fields = {k: v for k, v in fields.items() if k in _PROJECT_EDITABLE}
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with connect() as conn:
            conn.execute(f"UPDATE projects SET {sets} WHERE id = ?", (*fields.values(), project_id))
    return get_project(project_id)


def delete_project(project_id: int) -> None:
    with connect() as conn:
        run_ids = [r["id"] for r in _rows(conn.execute("SELECT id FROM runs WHERE log_ref IS NOT NULL AND project_id = ?",
                                                       (project_id,)))]
    delete_run_logs(run_ids)
    with connect() as conn:
        conn.execute("DELETE FROM env_credentials WHERE env_id IN (SELECT id FROM environments WHERE project_id = ?)", (project_id,))
        conn.execute("DELETE FROM environments WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM dev_credentials WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM dev_vars WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM ci_runs WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM metric_explorations WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM grants WHERE project_id = ?", (project_id,))
        for table in ("report_access", "report_stars", "ai_usage", "governance_marks", "governance_progress", "sprint_releases", "rollbacks"):
            conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM settings WHERE key = ?", (f"ai:project:{project_id}",))
        conn.execute("DELETE FROM secrets WHERE name = ?", (f"AI_KEY_P{project_id}",))
        conn.execute("DELETE FROM deployments WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM releases WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM slas WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM model_templates WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM glossary_terms WHERE project_id = ?", (project_id,))
        for table in ("contract_checks", "contract_consumers", "contract_versions"):
            conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM alert_channels WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM bi_dashboards WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM bi_connections WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))


# ---- settings -------------------------------------------------------------

def get_setting(key: str) -> str | None:
    with connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row and row["value"] else None


def set_setting(key: str, value: str | None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def settings_like(prefix: str) -> dict[str, str]:
    """All settings whose key starts with a prefix."""
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings WHERE substr(key, 1, ?) = ?", (len(prefix), prefix)).fetchall()
        return {r["key"]: r["value"] for r in rows if r["value"] is not None}


def put_settings(values: dict[str, str | None]) -> None:
    """Write several settings together; None removes one."""
    with connect() as conn:
        for key, value in values.items():
            if value is None:
                conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                             (key, value))


# ---- AI: what it used (never what was asked or answered) --------------------

def add_ai_usage(project_id: int | None, username: str | None, feature: str, provider: str, model: str, own: bool,
                 status: str, input_tokens: int, output_tokens: int) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO ai_usage (at, project_id, username, feature, provider, model, own, status, input_tokens, output_tokens)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (now(), project_id, username, feature, provider, model, int(own), status, input_tokens, output_tokens))
        conn.execute("DELETE FROM ai_usage WHERE at < ?", (ago(days=400),))


def ai_tokens(since: str, own_project: int | None = None) -> int:
    """Tokens used since a moment: through the installation's provider, or through one project's own."""
    where, args = ("own = 1 AND project_id = ?", (own_project,)) if own_project is not None else ("own = 0", ())
    with connect() as conn:
        row = conn.execute(f"SELECT SUM(input_tokens + output_tokens) AS n FROM ai_usage WHERE at >= ? AND {where}", (since, *args)).fetchone()
    return int(row["n"] or 0)


def ai_usage(since: str, project_id: int | None = None) -> list[dict[str, Any]]:
    where, args = (" AND project_id = ?", (project_id,)) if project_id is not None else ("", ())
    with connect() as conn:
        return _rows(conn.execute(
            "SELECT project_id, username, feature, model, own, COUNT(*) AS requests, SUM(CASE WHEN status = 'ok' THEN 0 ELSE 1 END) AS failed,"
            " SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens FROM ai_usage"
            f" WHERE at >= ?{where} GROUP BY project_id, username, feature, model, own ORDER BY SUM(input_tokens + output_tokens) DESC", (since, *args)))


# ---- runs -----------------------------------------------------------------

def create_run(project_id: int, command: str, source: str = "app", user: dict[str, Any] | None = None,
               workspace: str | None = None, job_run_id: int | None = None, git_branch: str | None = None) -> int:
    with connect() as conn:
        run_id = conn.insert(
            "INSERT INTO runs (project_id, command, status, source, started_at, user_id, username, workspace,"
            " job_run_id, git_branch) VALUES (?, ?, 'running', ?, ?, ?, ?, ?, ?, ?)",
            (project_id, command, source, now(), (user or {}).get("id"), (user or {}).get("username"),
             workspace, job_run_id, git_branch),
        )
        ref = runlogs.new_ref(run_id)  # the log goes to a file or object storage; the row keeps the pointer
        if ref:
            conn.execute("UPDATE runs SET log_ref = ? WHERE id = ?", (ref, run_id))
            _log_refs[run_id] = ref
        return run_id


def set_run_status(run_id: int, status: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run_id))


_log_refs: dict[int, str | None] = {}  # run id -> where its log lives (None: in the database); never changes while a run is live


def _log_ref(run_id: int) -> str | None:
    if run_id not in _log_refs:
        with connect() as conn:
            row = _one(conn.execute("SELECT log_ref FROM runs WHERE id = ?", (run_id,)))
        if row is None:
            return None
        if len(_log_refs) > 2000:
            _log_refs.clear()
        _log_refs[run_id] = row["log_ref"] or None
    return _log_refs[run_id]


def run_log_chunk(run_id: int, offset: int) -> tuple[str, str, int]:
    """(status, the log after `offset`, the offset to ask from next). The offset is in bytes for logs in files
    or object storage and in characters for an old log still in the database."""
    with connect() as conn:
        row = _one(conn.execute("SELECT status, log_ref FROM runs WHERE id = ?", (run_id,)))
        if not row:
            return "error", "", offset
        if not row["log_ref"]:
            tail = _one(conn.execute("SELECT SUBSTR(log, ?) AS tail FROM runs WHERE id = ?", (offset + 1, run_id)))
            text = (tail or {}).get("tail") or ""
            return row["status"], text, offset + len(text)
    text, new = runlogs.read_from(row["log_ref"], offset)
    return row["status"], text, new


def run_log_since(run_id: int, offset: int) -> tuple[str, str]:
    """(status, the log after `offset`), for following runs on other runners."""
    status, text, _ = run_log_chunk(run_id, offset)
    return status, text


def append_log(run_id: int, text: str) -> None:
    ref = _log_ref(run_id)
    if ref:
        runlogs.append(ref, text)
        return
    with connect() as conn:
        conn.execute("UPDATE runs SET log = log || ? WHERE id = ?", (text, run_id))


def migrate_db_logs(limit: int = 200) -> int:
    """Move the logs of finished runs out of the database into the configured log store. Returns how many moved."""
    if runlogs.mode() == "db":
        return 0
    moved = 0
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT id, log FROM runs WHERE log_ref IS NULL AND log <> '' AND finished_at IS NOT NULL ORDER BY id LIMIT ?",
            (limit,)))
    for r in rows:
        ref = runlogs.new_ref(r["id"])
        runlogs.append(ref, r["log"])  # type: ignore[arg-type]
        runlogs.flush(ref)
        with connect() as conn:  # the pointer goes in first-class: the old text is dropped only once the copy exists
            conn.execute("UPDATE runs SET log_ref = ?, log = '' WHERE id = ? AND log_ref IS NULL", (ref, r["id"]))
        _log_refs.pop(r["id"], None)
        moved += 1
    return moved


def delete_run_logs(run_ids: list[int]) -> None:
    """Remove the stored log files of runs that are being deleted."""
    if not run_ids:
        return
    for i in range(0, len(run_ids), 500):
        part = run_ids[i:i + 500]
        with connect() as conn:
            refs = [r["log_ref"] for r in _rows(conn.execute(
                f"SELECT log_ref FROM runs WHERE log_ref IS NOT NULL AND id IN ({','.join('?' * len(part))})", part))]
        for ref in refs:
            runlogs.delete(ref)
    for rid in run_ids:
        _log_refs.pop(rid, None)


def finish_run(run_id: int, status: str, exit_code: int | None, elapsed: float | None) -> None:
    ref = _log_ref(run_id)
    if ref:
        runlogs.flush(ref)  # object storage: the last lines are written before anyone sees the run as finished
    with connect() as conn:
        conn.execute(
            "UPDATE runs SET status = ?, exit_code = ?, elapsed = ?, finished_at = ? WHERE id = ?",
            (status, exit_code, elapsed, now(), run_id),
        )


def invocation_exists(project_id: int, invocation_id: str) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM runs WHERE project_id = ? AND invocation_id = ?", (project_id, invocation_id)
        ).fetchone()
        return row is not None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def node_results_since(project_id: int, since: str, workspace: str | None = None,
                       scopes: list[str] | None = None) -> list[dict[str, Any]]:
    """Every node result since a time, oldest first: for health scores, the advisor and cost.

    With a workspace (or `scopes`, several), only those workspaces' runs; otherwise every run except
    pull request CI."""
    where = "r.project_id = ? AND COALESCE(n.completed_at, r.started_at) >= ?"
    params: list[Any] = [project_id, since]
    if scopes is not None:
        where += f" AND COALESCE(r.workspace, 'main') IN ({','.join('?' * len(scopes))})"
        params.extend(scopes)
    elif workspace is None:
        where += " AND COALESCE(r.workspace, 'main') NOT LIKE 'ci:%'"
    else:
        where += " AND COALESCE(r.workspace, 'main') = ?"
        params.append(workspace)
    with connect() as conn:
        return _rows(conn.execute(
            "SELECT n.unique_id, n.resource_type, n.status, n.execution_time, n.rows_affected, n.bytes_billed,"
            " n.bytes_processed, n.slot_ms, COALESCE(n.completed_at, r.finished_at, r.started_at) AS at,"
            " r.id AS run_id, r.job_run_id, COALESCE(r.workspace, 'main') AS workspace, r.command"
            f" FROM run_nodes n JOIN runs r ON r.id = n.run_id WHERE {where} ORDER BY r.id", tuple(params)))


def attach_run_results(run_id: int, run_results: dict[str, Any], resource_types: dict[str, str]) -> None:
    """Store the per-node results of a run_results.json against a run."""
    invocation_id = run_results.get("metadata", {}).get("invocation_id")
    rows = []
    for r in run_results.get("results", []):
        timing = {t.get("name"): t for t in r.get("timing") or []}
        execute = timing.get("execute") or timing.get("compile") or {}
        adapter = r.get("adapter_response") or {}
        uid = r.get("unique_id", "")
        rows.append((
            run_id,
            uid,
            resource_types.get(uid) or uid.split(".", 1)[0],
            r.get("status"),
            r.get("execution_time"),
            r.get("message"),
            r.get("failures"),
            adapter.get("rows_affected"),
            execute.get("started_at"),
            execute.get("completed_at"),
            # BigQuery reports what a query scanned and was billed for
            _int(adapter.get("bytes_processed")),
            _int(adapter.get("bytes_billed")),
            _int(adapter.get("slot_ms")),
        ))
    with connect() as conn:
        conn.execute("DELETE FROM run_nodes WHERE run_id = ?", (run_id,))
        conn.executemany(
            "INSERT INTO run_nodes (run_id, unique_id, resource_type, status, execution_time, message, failures,"
            " rows_affected, started_at, completed_at, bytes_processed, bytes_billed, slot_ms)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        if invocation_id:
            dup = conn.execute(
                "SELECT 1 FROM runs WHERE invocation_id = ? AND id <> ? AND project_id ="
                " (SELECT project_id FROM runs WHERE id = ?)", (invocation_id, run_id, run_id)).fetchone()
            if not dup:  # the same invocation may already have been imported
                conn.execute("UPDATE runs SET invocation_id = ? WHERE id = ?", (invocation_id, run_id))


def import_run(project_id: int, run_results: dict[str, Any], resource_types: dict[str, str]) -> int | None:
    """Record a run_results.json produced outside the app (e.g. CI or a terminal)."""
    meta = run_results.get("metadata", {})
    invocation_id = meta.get("invocation_id")
    if invocation_id and invocation_exists(project_id, invocation_id):
        return None
    args = run_results.get("args") or {}
    command = " ".join(x for x in ["dbt", args.get("which", "")] if x).strip() or "dbt"
    statuses = {r.get("status") for r in run_results.get("results", [])}
    status = "error" if statuses & {"error", "fail", "runtime error"} else "success"
    started = meta.get("invocation_started_at") or meta.get("generated_at") or now()
    with connect() as conn:
        run_id = conn.insert(
            "INSERT INTO runs (project_id, command, status, source, started_at, finished_at, elapsed, log)"
            " VALUES (?, ?, ?, 'imported', ?, ?, ?, '')",
            (project_id, command, status, started, meta.get("generated_at"), run_results.get("elapsed_time")),
        )
    attach_run_results(run_id, run_results, resource_types)
    return run_id


def list_runs(project_id: int, limit: int = 100, workspace: str | None = None,
              job_run_id: int | None = None) -> list[dict[str, Any]]:
    where, params = "", [project_id]
    if workspace is not None:
        where += " AND COALESCE(r.workspace, 'main') = ?"
        params.append(workspace)
    if job_run_id is not None:
        where += " AND r.job_run_id = ?"
        params.append(job_run_id)
    with connect() as conn:
        return _rows(conn.execute(
            f"""
            SELECT r.id, r.command, r.status, r.source, r.invocation_id, r.started_at, r.finished_at,
                   r.elapsed, r.exit_code, r.username, r.workspace, r.job_run_id, r.git_branch,
                   SUM(CASE WHEN n.status IN ('success', 'pass') THEN 1 ELSE 0 END) AS passed,
                   SUM(CASE WHEN n.status IN ('error', 'fail', 'runtime error') THEN 1 ELSE 0 END) AS failed,
                   SUM(CASE WHEN n.status = 'warn' THEN 1 ELSE 0 END) AS warned,
                   SUM(CASE WHEN n.status = 'skipped' THEN 1 ELSE 0 END) AS skipped,
                   COUNT(n.unique_id) AS nodes
            FROM (SELECT * FROM runs r WHERE r.project_id = ? {where} ORDER BY r.id DESC LIMIT ?) r
            LEFT JOIN run_nodes n ON n.run_id = r.id
            GROUP BY r.id, r.command, r.status, r.source, r.invocation_id, r.started_at, r.finished_at,
                     r.elapsed, r.exit_code, r.username, r.workspace, r.job_run_id, r.git_branch
            ORDER BY r.id DESC
            """,
            (*params, limit),
        ))


def get_run(run_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        if not row:
            return None
        run = dict(row)
        run["nodes"] = _rows(conn.execute(
            "SELECT * FROM run_nodes WHERE run_id = ? ORDER BY started_at, unique_id", (run_id,)
        ))
    if run.get("log_ref"):
        run["log"] = runlogs.read_all(run["log_ref"])
    return run


def node_history(project_id: int, unique_id: str, limit: int = 30,
                 scopes: list[str] | None = None) -> list[dict[str, Any]]:
    """A node's recent results. `scopes` limits them to those workspaces ('main', a developer's own
    workspace, 'env:Production'); None means every run except pull request CI."""
    if scopes is None:
        where, extra = "AND COALESCE(r.workspace, 'main') NOT LIKE 'ci:%'", ()
    else:
        where, extra = f"AND COALESCE(r.workspace, 'main') IN ({','.join('?' * len(scopes))})", tuple(scopes)
    with connect() as conn:
        return _rows(conn.execute(
            f"""
            SELECT r.id AS run_id, r.command, r.started_at AS run_started_at, n.status, n.execution_time,
                   n.message, n.failures, n.rows_affected
            FROM run_nodes n JOIN runs r ON r.id = n.run_id
            WHERE r.project_id = ? AND n.unique_id = ? {where}
            ORDER BY r.id DESC LIMIT ?
            """,
            (project_id, unique_id, *extra, limit),
        ))


def project_stats(project_id: int, days: int = 30, scopes: list[str] | None = None) -> dict[str, Any]:
    """Run statistics. `scopes` limits them to those workspaces ('main', a developer's own,
    'env:Production'); None counts every run."""
    def only(alias: str) -> tuple[str, tuple]:
        if scopes is None:
            return "", ()
        return (f" AND COALESCE({alias}.workspace, 'main') IN ({','.join('?' * len(scopes))})"), tuple(scopes)

    with connect() as conn:
        w, wp = only("runs")
        daily = _rows(conn.execute(
            f"""
            SELECT substr(started_at, 1, 10) AS day,
                   COUNT(*) AS runs,
                   SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS succeeded,
                   SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS failed,
                   AVG(elapsed) AS avg_elapsed
            FROM runs WHERE project_id = ? AND started_at >= ?{w}
            GROUP BY substr(started_at, 1, 10) ORDER BY day
            """,
            (project_id, ago(days), *wp),
        ))
        w, wp = only("r")
        slowest = _rows(conn.execute(
            f"""
            SELECT n.unique_id, MAX(n.resource_type) AS resource_type, AVG(n.execution_time) AS avg_time,
                   MAX(n.execution_time) AS max_time, COUNT(*) AS executions
            FROM run_nodes n JOIN runs r ON r.id = n.run_id
            WHERE r.project_id = ? AND n.resource_type IN ('model', 'seed', 'snapshot'){w}
            GROUP BY n.unique_id ORDER BY avg_time DESC LIMIT 10
            """,
            (project_id, *wp),
        ))
        wq, wqp = only("q")
        flaky = _rows(conn.execute(
            f"""
            SELECT n.unique_id, MAX(n.resource_type) AS resource_type, COUNT(*) AS failures,
                   MAX(r.started_at) AS last_failure,
                   (SELECT m.message FROM run_nodes m JOIN runs q ON q.id = m.run_id
                     WHERE m.unique_id = n.unique_id AND q.project_id = ?{wq}
                       AND m.status IN ('error', 'fail', 'runtime error')
                     ORDER BY q.id DESC LIMIT 1) AS last_message,
                   -- passed in a later run: fixed, so it sorts below what is still broken
                   CASE WHEN (SELECT MAX(q.id) FROM run_nodes m JOIN runs q ON q.id = m.run_id
                               WHERE m.unique_id = n.unique_id AND q.project_id = ?{wq}
                                 AND m.status IN ('success', 'pass')) > MAX(r.id) THEN 1 ELSE 0 END AS fixed
            FROM run_nodes n JOIN runs r ON r.id = n.run_id
            WHERE r.project_id = ? AND n.status IN ('error', 'fail', 'runtime error'){w}
            GROUP BY n.unique_id ORDER BY fixed, failures DESC, n.unique_id LIMIT 10
            """,
            (project_id, *wqp, project_id, *wqp, project_id, *wp),
        ))
        w, wp = only("runs")
        totals = dict(conn.execute(
            f"""
            SELECT COUNT(*) AS runs,
                   SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS succeeded,
                   SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END) AS failed,
                   AVG(elapsed) AS avg_elapsed, MAX(started_at) AS last_run_at
            FROM runs WHERE project_id = ?{w}
            """,
            (project_id, *wp),
        ).fetchone())
    return {"totals": totals, "daily": daily, "slowest": slowest, "failing": flaky}


def latest_node_status(project_id: int, workspace: str | None = None) -> dict[str, dict[str, Any]]:
    """The most recent result for every node, for status badges on catalog and lineage.

    With a workspace, only runs from that workspace count ('main' is the shared checkout).
    """
    # CI runs build pull requests in their own schemas: they never count as the project's status
    ws = " AND COALESCE(r2.workspace, 'main') NOT LIKE 'ci:%'" if workspace is None \
        else " AND COALESCE(r2.workspace, 'main') = ?"
    params = (project_id,) if workspace is None else (project_id, workspace)
    with connect() as conn:
        # find each node's newest run once, then read that row: a subquery per row scanned the whole history
        rows = _rows(conn.execute(
            f"""
            SELECT n.unique_id, n.status, n.execution_time, r.started_at
            FROM run_nodes n JOIN runs r ON r.id = n.run_id
            JOIN (SELECT n2.unique_id AS uid, MAX(r2.id) AS rid FROM run_nodes n2 JOIN runs r2 ON r2.id = n2.run_id
                  WHERE r2.project_id = ?{ws} GROUP BY n2.unique_id) latest
              ON latest.uid = n.unique_id AND latest.rid = r.id
            """,
            params,
        ))
    return {r["unique_id"]: r for r in rows}


# ---- users, sessions, API tokens ---------------------------------------------------

_USER_FIELDS = {"username", "name", "email", "role", "password_hash", "provider", "subject", "github_login",
                "github_token", "disabled", "last_login_at", "dev_mode", "sso_groups", "role_source"}


def count_users() -> int:
    with connect() as conn:
        return int(conn.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"])


def list_users() -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM users ORDER BY username"))


def get_user(user_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)))


def find_user(username: str | None = None, provider: str | None = None, subject: str | None = None,
              email: str | None = None) -> dict[str, Any] | None:
    with connect() as conn:
        if provider and subject:
            row = _one(conn.execute("SELECT * FROM users WHERE provider = ? AND subject = ?", (provider, subject)))
            if row:
                return row
        if email:
            row = _one(conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", (email,)))
            if row:
                return row
        if username:
            return _one(conn.execute("SELECT * FROM users WHERE lower(username) = lower(?)", (username,)))
    return None


def create_user(**fields: Any) -> dict[str, Any]:
    fields = {k: v for k, v in fields.items() if k in _USER_FIELDS}
    fields["created_at"] = now()
    cols = ", ".join(fields)
    marks = ", ".join("?" for _ in fields)
    with connect() as conn:
        user_id = conn.insert(f"INSERT INTO users ({cols}) VALUES ({marks})", tuple(fields.values()))
    return get_user(user_id)  # type: ignore[return-value]


def update_user(user_id: int, **fields: Any) -> dict[str, Any] | None:
    fields = {k: v for k, v in fields.items() if k in _USER_FIELDS}
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with connect() as conn:
            conn.execute(f"UPDATE users SET {sets} WHERE id = ?", (*fields.values(), user_id))
    return get_user(user_id)


def delete_user(user_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM api_tokens WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM report_stars WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM team_members WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM grants WHERE principal = 'user' AND principal_id = ?", (user_id,))
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))


def count_admins() -> int:
    with connect() as conn:
        return int(conn.execute(
            "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND disabled = 0").fetchone()["n"])


def create_session(token_hash: str, user_id: int, expires_at: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now(),))
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                     (token_hash, user_id, now(), expires_at))


def session_user(token_hash: str) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled = 0", (token_hash, now())))


def delete_session(token_hash: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))


def delete_user_sessions(user_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


_TOKEN_COLS = "id, user_id, name, prefix, created_at, last_used_at, expires_at, role_cap, project_ids"


def _token_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is not None:
        raw = row.get("project_ids")
        row["project_ids"] = json.loads(raw) if raw else None
    return row


def create_api_token(user_id: int, name: str, token_hash: str, prefix: str, expires_at: str | None,
                     role_cap: str | None = None, project_ids: list[int] | None = None) -> dict:
    with connect() as conn:
        token_id = conn.insert(
            "INSERT INTO api_tokens (user_id, name, token_hash, prefix, created_at, expires_at, role_cap, project_ids)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, name, token_hash, prefix, now(), expires_at, role_cap,
             json.dumps(project_ids) if project_ids is not None else None))
        return _token_out(_one(conn.execute(f"SELECT {_TOKEN_COLS} FROM api_tokens WHERE id = ?",
                                            (token_id,))))  # type: ignore[return-value]


def get_api_token(token_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _token_out(_one(conn.execute(f"SELECT {_TOKEN_COLS} FROM api_tokens WHERE id = ?", (token_id,))))


def list_api_tokens(user_id: int | None = None) -> list[dict[str, Any]]:
    """A person's tokens, or every token (with its owner) when user_id is None."""
    with connect() as conn:
        if user_id is None:
            rows = _rows(conn.execute(
                "SELECT t.id, t.user_id, t.name, t.prefix, t.created_at, t.last_used_at, t.expires_at, t.role_cap,"
                " t.project_ids, u.username AS owner, u.provider AS owner_provider FROM api_tokens t"
                " JOIN users u ON u.id = t.user_id ORDER BY t.id DESC"))
        else:
            rows = _rows(conn.execute(f"SELECT {_TOKEN_COLS} FROM api_tokens WHERE user_id = ? ORDER BY id DESC",
                                      (user_id,)))
    return [_token_out(r) for r in rows]  # type: ignore[misc]


def delete_api_token(user_id: int | None, token_id: int) -> bool:
    with connect() as conn:
        if user_id is None:
            cur = conn.execute("DELETE FROM api_tokens WHERE id = ?", (token_id,))
        else:
            cur = conn.execute("DELETE FROM api_tokens WHERE id = ? AND user_id = ?", (token_id, user_id))
        return bool(getattr(cur, "rowcount", 1))


def expire_api_token(token_id: int, expires_at: str) -> None:
    with connect() as conn:
        conn.execute("UPDATE api_tokens SET expires_at = ? WHERE id = ?", (expires_at, token_id))


def api_token_user(token_hash: str) -> dict[str, Any] | None:
    """The token's owner, with ``_token`` describing the token (its role cap and project limits)."""
    with connect() as conn:
        row = _one(conn.execute(
            "SELECT u.*, t.id AS token_id, t.name AS token_name, t.role_cap AS token_role_cap,"
            " t.project_ids AS token_project_ids FROM api_tokens t JOIN users u ON u.id = t.user_id"
            " WHERE t.token_hash = ? AND (t.expires_at IS NULL OR t.expires_at > ?) AND u.disabled = 0",
            (token_hash, now())))
        if row:
            token_id = row.pop("token_id")
            raw = row.pop("token_project_ids")
            row["_token"] = {"id": token_id, "name": row.pop("token_name"), "role_cap": row.pop("token_role_cap"),
                             "project_ids": json.loads(raw) if raw else None}
            conn.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (now(), token_id))
        return row


def set_user_teams(user_id: int, wanted: set[int], managed: set[int]) -> None:
    """Put the person in the ``wanted`` teams and out of the other ``managed`` ones (teams the
    sign-in provider's groups control); their membership of any other team is left alone."""
    have = set(user_team_ids(user_id))
    with connect() as conn:
        for team_id in (wanted & managed) - have:
            conn.execute("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)", (team_id, user_id))
        for team_id in (managed - wanted) & have:
            conn.execute("DELETE FROM team_members WHERE team_id = ? AND user_id = ?", (team_id, user_id))


def count_runs(project_id: int | None = None, *, since: str | None = None, username: str | None = None,
               active: bool = False, interactive: bool = False) -> int:
    """Runs of a project (or all), optionally only those started since a time, by one person, still
    queued or running, or run by people (not scheduled jobs and not pull request checks)."""
    where, params = ["1 = 1"], []
    if project_id is not None:
        where.append("project_id = ?")
        params.append(project_id)
    if since:
        where.append("started_at >= ?")
        params.append(since)
    if username:
        where.append("username = ?")
        params.append(username)
    if active:
        where.append("status IN ('running', 'queued')")
    if interactive:
        where.append("job_run_id IS NULL AND COALESCE(workspace, 'main') NOT LIKE 'ci:%'")
    with connect() as conn:
        return int(conn.execute(f"SELECT COUNT(*) AS n FROM runs WHERE {' AND '.join(where)}",
                                tuple(params)).fetchone()["n"])


def runs_by_user(project_id: int | None, since: str) -> list[dict[str, Any]]:
    with connect() as conn:
        sql = ("SELECT COALESCE(username, '(scheduled)') AS username, COUNT(*) AS runs FROM runs"
               " WHERE started_at >= ?" + (" AND project_id = ?" if project_id is not None else "") +
               " GROUP BY COALESCE(username, '(scheduled)') ORDER BY runs DESC LIMIT 20")
        return _rows(conn.execute(sql, (since, project_id) if project_id is not None else (since,)))


# ---- audit log ------------------------------------------------------------------

def audit(user: dict[str, Any] | None, method: str, path: str, status: int, detail: str | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO audit_log (at, user_id, username, method, path, status, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (now(), (user or {}).get("id"), (user or {}).get("username"), method, path, status, detail))


def list_audit(limit: int = 200, before: int | None = None, username: str | None = None) -> list[dict[str, Any]]:
    where, params = [], []
    if before:
        where.append("id < ?")
        params.append(before)
    if username:
        where.append("username = ?")
        params.append(username)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with connect() as conn:
        return _rows(conn.execute(f"SELECT * FROM audit_log {clause} ORDER BY id DESC LIMIT ?", (*params, limit)))


# ---- jobs (orchestration) -----------------------------------------------------------

_JOB_FIELDS = {"name", "description", "steps", "target", "environment_id", "schedule", "timezone", "depends_on", "retries",
               "retry_delay", "timeout_minutes", "notify_url", "notify_on", "enabled", "pull_first", "next_run_at",
               "alert_channel_ids", "env_vars", "kind", "environment_ids", "run_on_change", "deps_first", "source", "source_file",
               "profile_after", "data_triggers", "min_gap_minutes", "publish_mode"}
_JOB_JSON = ("steps", "depends_on", "alert_channel_ids", "env_vars", "environment_ids", "data_triggers")


def _job_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        for key in _JOB_JSON:
            row[key] = json.loads(row.get(key) or "[]")
        row["enabled"] = bool(row["enabled"])
        row["pull_first"] = bool(row["pull_first"])
        row["run_on_change"] = bool(row.get("run_on_change"))
        row["deps_first"] = bool(row.get("deps_first"))
        row["profile_after"] = bool(row.get("profile_after"))
        row["kind"] = row.get("kind") or "job"
        if not row["environment_ids"] and row.get("environment_id"):
            row["environment_ids"] = [row["environment_id"]]
    return row


def _job_in(fields: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in fields.items() if k in _JOB_FIELDS}
    for key in _JOB_JSON:
        if key in out:
            out[key] = json.dumps(out[key] or [])
    for key in ("enabled", "pull_first", "run_on_change", "deps_first", "profile_after"):
        if key in out:
            out[key] = 1 if out[key] else 0
    return out


def list_jobs(project_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if project_id is None:
            rows = _rows(conn.execute("SELECT * FROM jobs ORDER BY project_id, name"))
        else:
            rows = _rows(conn.execute("SELECT * FROM jobs WHERE project_id = ? ORDER BY name", (project_id,)))
    return [_job_out(r) for r in rows]  # type: ignore[misc]


def get_job(job_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _job_out(_one(conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,))))


def create_job(project_id: int, created_by: str | None, **fields: Any) -> dict[str, Any]:
    data = _job_in(fields)
    data.update(project_id=project_id, created_by=created_by, created_at=now(), updated_at=now())
    cols = ", ".join(data)
    marks = ", ".join("?" for _ in data)
    with connect() as conn:
        job_id = conn.insert(f"INSERT INTO jobs ({cols}) VALUES ({marks})", tuple(data.values()))
    return get_job(job_id)  # type: ignore[return-value]


def update_job(job_id: int, **fields: Any) -> dict[str, Any] | None:
    data = _job_in(fields)
    data["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in data)
    with connect() as conn:
        conn.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*data.values(), job_id))
    return get_job(job_id)


def move_job_runs(from_job: int, to_job: int, environment_id: int) -> None:
    """Hand one environment's runs of a job to another job (used when a multi-environment job is split)."""
    with connect() as conn:
        conn.execute("UPDATE job_runs SET job_id = ? WHERE job_id = ? AND environment_id = ?", (to_job, from_job, environment_id))


def delete_job(job_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM job_runs WHERE job_id = ?", (job_id,))
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))


def due_jobs(at: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM jobs WHERE enabled = 1 AND schedule IS NOT NULL AND next_run_at IS NOT NULL"
            " AND next_run_at <= ?", (at,)))
    return [_job_out(r) for r in rows]  # type: ignore[misc]


def create_job_run(job: dict[str, Any], trigger: str, triggered_by: str | None,
                   upstream_job_run_id: int | None = None, attempt: int = 1, status: str = "queued",
                   commit_sha: str | None = None, commit_message: str | None = None,
                   environment_id: int | None = None) -> int:
    with connect() as conn:
        return conn.insert(
            "INSERT INTO job_runs (job_id, project_id, environment_id, status, trigger, triggered_by,"
            " upstream_job_run_id, attempt, queued_at, commit_sha, commit_message)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (job["id"], job["project_id"], environment_id or job.get("environment_id"), status, trigger, triggered_by,
             upstream_job_run_id, attempt, now(), commit_sha, commit_message))


def update_job_run(job_run_id: int, **fields: Any) -> None:
    allowed = {"status", "started_at", "finished_at", "elapsed", "error", "attempt", "commit_sha", "commit_message",
               "instance", "publish_note"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with connect() as conn:
            conn.execute(f"UPDATE job_runs SET {sets} WHERE id = ?", (*fields.values(), job_run_id))


def get_job_run(job_run_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = _one(conn.execute(
            "SELECT jr.*, j.name AS job_name FROM job_runs jr JOIN jobs j ON j.id = jr.job_id WHERE jr.id = ?",
            (job_run_id,)))
    if row:
        row["steps"] = list_runs(row["project_id"], 100, job_run_id=job_run_id)[::-1]
    return row


def list_job_runs(project_id: int | None = None, job_id: int | None = None, limit: int = 100,
                  status: str | None = None) -> list[dict[str, Any]]:
    where, params = [], []
    if project_id is not None:
        where.append("jr.project_id = ?")
        params.append(project_id)
    if job_id is not None:
        where.append("jr.job_id = ?")
        params.append(job_id)
    if status:
        where.append("jr.status = ?")
        params.append(status)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with connect() as conn:
        return _rows(conn.execute(
            f"SELECT jr.*, j.name AS job_name FROM job_runs jr JOIN jobs j ON j.id = jr.job_id {clause}"
            " ORDER BY jr.id DESC LIMIT ?", (*params, limit)))


def last_job_runs(project_id: int) -> dict[int, dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT jr.* FROM job_runs jr WHERE jr.project_id = ? AND jr.id ="
            " (SELECT MAX(id) FROM job_runs x WHERE x.job_id = jr.job_id)", (project_id,)))
    return {r["job_id"]: r for r in rows}


def fail_stale_job_runs() -> None:
    """Runs left 'running' or 'queued' by a server restart can never finish: mark them failed."""
    with connect() as conn:
        conn.execute("UPDATE job_runs SET status = 'error', error = 'The server restarted during this run',"
                     " finished_at = ? WHERE status IN ('queued', 'running')", (now(),))
        conn.execute("UPDATE runs SET status = 'error', finished_at = ? WHERE status = 'running'", (now(),))


def dumps(value: Any) -> str:
    return json.dumps(value, default=str)


# ---- environments and developer credentials ------------------------------------------

_ENV_FIELDS = {"name", "kind", "branch", "target", "threads", "dbt_vars", "env_vars",
               "approval", "approvers", "approvals_needed", "runner_pool", "auto_deploy", "seen_sha", "sort_order", "merge_role",
               "develop_run"}


def _env_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["env_vars"] = json.loads(row.get("env_vars") or "[]")
        row["approvers"] = json.loads(row.get("approvers") or "[]")
        row["approval"] = row.get("approval") or "none"
        row["approvals_needed"] = row.get("approvals_needed") or 1
        row["auto_deploy"] = bool(row.get("auto_deploy", 1))
    return row


def list_environments(project_id: int) -> list[dict[str, Any]]:
    # Development first, Production last, the environments in between in the order an admin set (sort_order)
    order = "CASE kind WHEN 'development' THEN 0 WHEN 'production' THEN 2 ELSE 1 END, sort_order, id"
    with connect() as conn:
        rows = _rows(conn.execute(f"SELECT * FROM environments WHERE project_id = ? ORDER BY {order}",
                                  (project_id,)))
    return [_env_out(r) for r in rows]  # type: ignore[misc]


def get_environment(env_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _env_out(_one(conn.execute("SELECT * FROM environments WHERE id = ?", (env_id,))))


def create_environment(project_id: int, **fields: Any) -> dict[str, Any]:
    data = {k: v for k, v in fields.items() if k in _ENV_FIELDS}
    if "auto_deploy" in data:
        data["auto_deploy"] = 1 if data["auto_deploy"] else 0
    data["env_vars"] = json.dumps(data.get("env_vars") or [])
    if "approvers" in data:
        data["approvers"] = json.dumps(data["approvers"] or [])
    data.update(project_id=project_id, created_at=now(), updated_at=now())
    cols, marks = ", ".join(data), ", ".join("?" for _ in data)
    with connect() as conn:
        env_id = conn.insert(f"INSERT INTO environments ({cols}) VALUES ({marks})", tuple(data.values()))
    return get_environment(env_id)  # type: ignore[return-value]


def update_environment(env_id: int, **fields: Any) -> dict[str, Any] | None:
    data = {k: v for k, v in fields.items() if k in _ENV_FIELDS}
    if "auto_deploy" in data:
        data["auto_deploy"] = 1 if data["auto_deploy"] else 0
    for key in ("env_vars", "approvers"):
        if key in data:
            data[key] = json.dumps(data[key] or [])
    data["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in data)
    with connect() as conn:
        conn.execute(f"UPDATE environments SET {sets} WHERE id = ?", (*data.values(), env_id))
    return get_environment(env_id)


def delete_environment(env_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM env_credentials WHERE env_id = ?", (env_id,))
        conn.execute("DELETE FROM slas WHERE environment_id = ?", (env_id,))
        conn.execute("DELETE FROM report_access WHERE environment_id = ?", (env_id,))
        conn.execute("DELETE FROM environments WHERE id = ?", (env_id,))


def get_dev_credentials(user_id: int, project_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = _one(conn.execute("SELECT fields FROM dev_credentials WHERE user_id = ? AND project_id = ?",
                                (user_id, project_id)))
    return json.loads(row["fields"]) if row else {}


def set_dev_credentials(user_id: int, project_id: int, fields: dict[str, Any] | None) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM dev_credentials WHERE user_id = ? AND project_id = ?", (user_id, project_id))
        if fields:
            conn.execute("INSERT INTO dev_credentials (user_id, project_id, fields, updated_at) VALUES (?, ?, ?, ?)",
                         (user_id, project_id, json.dumps(fields), now()))


def get_env_credentials(user_id: int, env_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = _one(conn.execute("SELECT fields FROM env_credentials WHERE user_id = ? AND env_id = ?", (user_id, env_id)))
    return json.loads(row["fields"]) if row else {}


def set_env_credentials(user_id: int, env_id: int, fields: dict[str, Any] | None) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM env_credentials WHERE user_id = ? AND env_id = ?", (user_id, env_id))
        if fields:
            conn.execute("INSERT INTO env_credentials (user_id, env_id, fields, updated_at) VALUES (?, ?, ?, ?)",
                         (user_id, env_id, json.dumps(fields), now()))


def get_dev_vars(user_id: int, project_id: int) -> dict[str, Any]:
    with connect() as conn:
        row = _one(conn.execute("SELECT dbt_vars, env_vars FROM dev_vars WHERE user_id = ? AND project_id = ?",
                                (user_id, project_id)))
    if not row:
        return {}
    return {"dbt_vars": row["dbt_vars"], "env_vars": json.loads(row["env_vars"] or "[]")}


def set_dev_vars(user_id: int, project_id: int, dbt_vars: str | None, env_vars: list[dict[str, Any]]) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM dev_vars WHERE user_id = ? AND project_id = ?", (user_id, project_id))
        if dbt_vars or env_vars:
            conn.execute("INSERT INTO dev_vars (user_id, project_id, dbt_vars, env_vars, updated_at)"
                         " VALUES (?, ?, ?, ?, ?)", (user_id, project_id, dbt_vars, json.dumps(env_vars), now()))


# ---- CI runs (pull request builds) ----------------------------------------------------------

_CI_FIELDS = {"pr_number", "title", "head_ref", "head_sha", "base_ref", "author", "trigger", "status",
              "schema_name", "compare_env", "run_ids", "impact", "data_diff", "error", "started_at",
              "finished_at"}
_CI_JSON = ("run_ids", "impact", "data_diff")


def _ci_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        for key in _CI_JSON:
            row[key] = json.loads(row[key]) if row.get(key) else ([] if key == "run_ids" else None)
    return row


def _ci_in(fields: dict[str, Any]) -> dict[str, Any]:
    data = {k: v for k, v in fields.items() if k in _CI_FIELDS}
    for key in _CI_JSON:
        if key in data and data[key] is not None:
            data[key] = dumps(data[key])
    return data


def create_ci_run(project_id: int, **fields: Any) -> dict[str, Any]:
    data = _ci_in(fields)
    data.update(project_id=project_id, created_at=now())
    cols, marks = ", ".join(data), ", ".join("?" for _ in data)
    with connect() as conn:
        ci_id = conn.insert(f"INSERT INTO ci_runs ({cols}) VALUES ({marks})", tuple(data.values()))
    return get_ci_run(ci_id)  # type: ignore[return-value]


def update_ci_run(ci_id: int, **fields: Any) -> None:
    data = _ci_in(fields)
    if not data:
        return
    sets = ", ".join(f"{k} = ?" for k in data)
    with connect() as conn:
        conn.execute(f"UPDATE ci_runs SET {sets} WHERE id = ?", (*data.values(), ci_id))


def get_ci_run(ci_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _ci_out(_one(conn.execute("SELECT * FROM ci_runs WHERE id = ?", (ci_id,))))


def list_ci_runs(project_id: int, limit: int = 100, pr_number: int | None = None) -> list[dict[str, Any]]:
    where, params = "", [project_id]
    if pr_number is not None:
        where, params = " AND pr_number = ?", [project_id, pr_number]
    with connect() as conn:
        rows = _rows(conn.execute(
            f"SELECT * FROM ci_runs WHERE project_id = ?{where} ORDER BY id DESC LIMIT ?", (*params, limit)))
    return [_ci_out(r) for r in rows]  # type: ignore[misc]


def fail_stale_ci_runs() -> None:
    """CI runs left queued or running by a restart never finish: mark them as errors."""
    with connect() as conn:
        conn.execute("UPDATE ci_runs SET status = 'error', error = 'The server restarted during this run', "
                     "finished_at = ? WHERE status IN ('queued', 'running')", (now(),))


# ---- saved metric explorations ------------------------------------------------------------------

def list_explorations(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM metric_explorations WHERE project_id = ? ORDER BY name", (project_id,)))
    for r in rows:
        r["spec"] = json.loads(r["spec"])
    return rows


def get_exploration(exp_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        row = _one(conn.execute("SELECT * FROM metric_explorations WHERE id = ?", (exp_id,)))
    if row:
        row["spec"] = json.loads(row["spec"])
    return row


def create_exploration(project_id: int, name: str, spec: dict[str, Any], created_by: str | None) -> dict[str, Any]:
    with connect() as conn:
        exp_id = conn.insert("INSERT INTO metric_explorations (project_id, name, spec, created_by, created_at) "
                             "VALUES (?, ?, ?, ?, ?)", (project_id, name, dumps(spec), created_by, now()))
    return get_exploration(exp_id)  # type: ignore[return-value]


def update_exploration(exp_id: int, name: str, spec: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        conn.execute("UPDATE metric_explorations SET name = ?, spec = ? WHERE id = ?", (name, dumps(spec), exp_id))
    return get_exploration(exp_id)  # type: ignore[return-value]


def delete_exploration(exp_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM metric_explorations WHERE id = ?", (exp_id,))


# ---- teams, access grants, approvals and deployments ---------------------------------------------

def list_teams() -> list[dict[str, Any]]:
    with connect() as conn:
        teams = _rows(conn.execute("SELECT * FROM teams ORDER BY name"))
        members = _rows(conn.execute(
            "SELECT tm.team_id, u.id, u.username, u.name FROM team_members tm JOIN users u ON u.id = tm.user_id"
            " ORDER BY u.username"))
    for t in teams:
        t["members"] = [{"id": m["id"], "username": m["username"], "name": m["name"]}
                        for m in members if m["team_id"] == t["id"]]
    return teams


def get_team(team_id: int) -> dict[str, Any] | None:
    return next((t for t in list_teams() if t["id"] == team_id), None)


def create_team(name: str, description: str | None) -> dict[str, Any]:
    with connect() as conn:
        team_id = conn.insert("INSERT INTO teams (name, description, created_at) VALUES (?, ?, ?)",
                              (name, description, now()))
    return get_team(team_id)  # type: ignore[return-value]


def update_team(team_id: int, name: str, description: str | None, member_ids: list[int]) -> dict[str, Any] | None:
    with connect() as conn:
        conn.execute("UPDATE teams SET name = ?, description = ? WHERE id = ?", (name, description, team_id))
        conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
        conn.executemany("INSERT INTO team_members (team_id, user_id) VALUES (?, ?)",
                         [(team_id, uid) for uid in sorted(set(member_ids))])
    return get_team(team_id)


def delete_team(team_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM grants WHERE principal = 'team' AND principal_id = ?", (team_id,))
        conn.execute("DELETE FROM team_members WHERE team_id = ?", (team_id,))
        conn.execute("DELETE FROM teams WHERE id = ?", (team_id,))


def user_team_ids(user_id: int) -> list[int]:
    with connect() as conn:
        return [r["team_id"] for r in _rows(conn.execute("SELECT team_id FROM team_members WHERE user_id = ?",
                                                         (user_id,)))]


def list_grants(project_id: int | None = None) -> list[dict[str, Any]]:
    sql = ("SELECT g.*, COALESCE(u.username, t.name) AS principal_name FROM grants g"
           " LEFT JOIN users u ON g.principal = 'user' AND u.id = g.principal_id"
           " LEFT JOIN teams t ON g.principal = 'team' AND t.id = g.principal_id")
    with connect() as conn:
        if project_id is None:
            return _rows(conn.execute(sql + " ORDER BY g.id"))
        return _rows(conn.execute(sql + " WHERE g.project_id = ? ORDER BY g.id", (project_id,)))


def grants_for(user_id: int, team_ids: list[int], project_id: int) -> list[dict[str, Any]]:
    out = []
    for g in list_grants(project_id):
        if (g["principal"] == "user" and g["principal_id"] == user_id) or \
                (g["principal"] == "team" and g["principal_id"] in team_ids):
            out.append(g)
    return out


def create_grant(project_id: int, environment_id: int | None, principal: str, principal_id: int, role: str,
                 created_by: str | None, source: str | None = None) -> dict[str, Any]:
    with connect() as conn:
        conn.execute("DELETE FROM grants WHERE project_id = ? AND principal = ? AND principal_id = ? AND "
                     + ("environment_id IS NULL" if environment_id is None else "environment_id = ?"),
                     (project_id, principal, principal_id) + (() if environment_id is None else (environment_id,)))
        grant_id = conn.insert(
            "INSERT INTO grants (project_id, environment_id, principal, principal_id, role, created_by, created_at,"
            " source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, environment_id, principal, principal_id, role, created_by, now(), source))
    return next(g for g in list_grants(project_id) if g["id"] == grant_id)


def replace_sso_grants(user_id: int, wanted: dict[int, str]) -> None:
    """Make a person's sign-in-managed project grants exactly `wanted` (project id -> role).
    A grant an admin made by hand for the whole project is never touched or overridden."""
    with connect() as conn:
        conn.execute("DELETE FROM grants WHERE principal = 'user' AND principal_id = ? AND source = 'sso'",
                     (user_id,))
        for project_id, role in wanted.items():
            if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                continue
            if conn.execute("SELECT 1 FROM grants WHERE project_id = ? AND principal = 'user' AND principal_id = ?"
                            " AND environment_id IS NULL", (project_id, user_id)).fetchone():
                continue
            conn.execute(
                "INSERT INTO grants (project_id, environment_id, principal, principal_id, role, created_by,"
                " created_at, source) VALUES (?, NULL, 'user', ?, ?, 'single sign-on', ?, 'sso')",
                (project_id, user_id, role, now()))


def delete_whole_project_grant(project_id: int, principal: str, principal_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM grants WHERE project_id = ? AND principal = ? AND principal_id = ? AND "
                     "environment_id IS NULL", (project_id, principal, principal_id))


def get_grant(grant_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT * FROM grants WHERE id = ?", (grant_id,)))


def delete_grant(grant_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM grants WHERE id = ?", (grant_id,))


def delete_env_grants(env_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM grants WHERE environment_id = ?", (env_id,))


def add_approval(job_run_id: int, user: dict[str, Any], decision: str, comment: str | None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO approvals (job_run_id, user_id, username, decision, comment, at)"
                     " VALUES (?, ?, ?, ?, ?, ?)",
                     (job_run_id, user.get("id"), user.get("username"), decision, comment, now()))


def list_approvals(job_run_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM approvals WHERE job_run_id = ? ORDER BY id", (job_run_id,)))


_DEPLOY_JSON = ("commits", "files", "approved_by")


def _deploy_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        for key in _DEPLOY_JSON:
            row[key] = json.loads(row.get(key) or "[]")
    return row


def create_deployment(**fields: Any) -> dict[str, Any]:
    data = {k: (dumps(v) if k in _DEPLOY_JSON else v) for k, v in fields.items()}
    cols, marks = ", ".join(data), ", ".join("?" for _ in data)
    with connect() as conn:
        dep_id = conn.insert(f"INSERT INTO deployments ({cols}) VALUES ({marks})", tuple(data.values()))
        return _deploy_out(_one(conn.execute("SELECT * FROM deployments WHERE id = ?", (dep_id,))))  # type: ignore[return-value]


def list_deployments(project_id: int, environment_id: int | None = None, limit: int = 100,
                     status: str | None = None) -> list[dict[str, Any]]:
    where, params = ["project_id = ?"], [project_id]
    if environment_id is not None:
        where.append("environment_id = ?")
        params.append(environment_id)
    if status:
        where.append("status = ?")
        params.append(status)
    with connect() as conn:
        rows = _rows(conn.execute(f"SELECT * FROM deployments WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT ?",
                                  (*params, limit)))
    return [_deploy_out(r) for r in rows]  # type: ignore[misc]


def create_release(**fields: Any) -> dict[str, Any]:
    data = {k: (dumps(v) if k == "data" else v) for k, v in fields.items()}
    cols, marks = ", ".join(data), ", ".join("?" for _ in data)
    with connect() as conn:
        rid = conn.insert(f"INSERT INTO releases ({cols}) VALUES ({marks})", tuple(data.values()))
        return _release_out(_one(conn.execute("SELECT * FROM releases WHERE id = ?", (rid,))))  # type: ignore[return-value]


def _release_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["data"] = json.loads(row.get("data") or "{}")
        row["edited"] = bool(row.get("edited"))
    return row


def get_release(release_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _release_out(_one(conn.execute("SELECT * FROM releases WHERE id = ?", (release_id,))))


def get_release_for(environment_id: int, to_sha: str) -> dict[str, Any] | None:
    with connect() as conn:
        return _release_out(_one(conn.execute(
            "SELECT * FROM releases WHERE environment_id = ? AND to_sha = ? ORDER BY id DESC LIMIT 1", (environment_id, to_sha))))


def update_release(release_id: int, **fields: Any) -> dict[str, Any] | None:
    data = {k: (dumps(v) if k == "data" else (1 if v is True else 0 if v is False else v))
            for k, v in fields.items() if k in ("title", "notes", "data", "edited", "edited_by")}
    if data:
        sets = ", ".join(f"{k} = ?" for k in data)
        with connect() as conn:
            conn.execute(f"UPDATE releases SET {sets} WHERE id = ?", (*data.values(), release_id))
    return get_release(release_id)


def list_releases(project_id: int, environment_ids: list[int] | None = None, since: str | None = None,
                  until: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    where, params = ["project_id = ?"], [project_id]
    if environment_ids is not None:
        if not environment_ids:
            return []
        where.append(f"environment_id IN ({', '.join('?' for _ in environment_ids)})")
        params += list(environment_ids)
    if since:
        where.append("released_at >= ?")
        params.append(since)
    if until:
        where.append("released_at < ?")
        params.append(until)
    with connect() as conn:
        rows = _rows(conn.execute(f"SELECT * FROM releases WHERE {' AND '.join(where)} ORDER BY released_at DESC, id DESC LIMIT ?",
                                  (*params, limit)))
    return [_release_out(r) for r in rows]  # type: ignore[misc]


# ---- sprint releases and rollbacks ------------------------------------------------

def _json_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["data"] = json.loads(row.get("data") or "{}")
        for key in ("edited", "allowed"):
            if key in row:
                row[key] = bool(row[key])
    return row


def _json_insert(table: str, fields: dict[str, Any]) -> dict[str, Any]:
    data = {k: (dumps(v) if k == "data" else v) for k, v in fields.items()}
    with connect() as conn:
        rid = conn.insert(f"INSERT INTO {table} ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})", tuple(data.values()))
        return _json_out(_one(conn.execute(f"SELECT * FROM {table} WHERE id = ?", (rid,))))  # type: ignore[return-value]


def _json_update(table: str, row_id: int, fields: dict[str, Any]) -> None:
    data = {k: (dumps(v) if k == "data" else int(v) if isinstance(v, bool) else v) for k, v in fields.items()}
    with connect() as conn:
        conn.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in data)} WHERE id = ?", (*data.values(), row_id))


def create_sprint(**fields: Any) -> dict[str, Any]:
    return _json_insert("sprint_releases", fields)


def get_sprint(sprint_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _json_out(_one(conn.execute("SELECT * FROM sprint_releases WHERE id = ?", (sprint_id,))))


def update_sprint(sprint_id: int, **fields: Any) -> dict[str, Any] | None:
    _json_update("sprint_releases", sprint_id, fields)
    return get_sprint(sprint_id)


def delete_sprint(sprint_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM sprint_releases WHERE id = ?", (sprint_id,))


def list_sprints(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM sprint_releases WHERE project_id = ? ORDER BY ends_on DESC, id DESC", (project_id,)))
    return [_json_out(r) for r in rows]  # type: ignore[misc]


def create_rollback(**fields: Any) -> dict[str, Any]:
    return _json_insert("rollbacks", fields)


def update_rollback(rollback_id: int, **fields: Any) -> None:
    _json_update("rollbacks", rollback_id, fields)


def list_rollbacks(project_id: int, environment_id: int | None = None) -> list[dict[str, Any]]:
    """Newest first."""
    where, params = "project_id = ?", [project_id]
    if environment_id is not None:
        where += " AND environment_id = ?"
        params.append(environment_id)
    with connect() as conn:
        rows = _rows(conn.execute(f"SELECT * FROM rollbacks WHERE {where} ORDER BY id DESC LIMIT 200", tuple(params)))
    return [_json_out(r) for r in rows]  # type: ignore[misc]


def last_deployed_sha(environment_id: int) -> str | None:
    with connect() as conn:
        row = _one(conn.execute("SELECT commit_sha FROM deployments WHERE environment_id = ? AND status = 'success'"
                                " AND commit_sha IS NOT NULL ORDER BY id DESC LIMIT 1", (environment_id,)))
    return row["commit_sha"] if row else None


def audit_for_paths(paths: list[str], limit: int = 100) -> list[dict[str, Any]]:
    if not paths:
        return []
    marks = ", ".join("?" for _ in paths)
    with connect() as conn:
        return _rows(conn.execute(f"SELECT * FROM audit_log WHERE path IN ({marks}) AND status < 400"
                                  " ORDER BY id DESC LIMIT ?", (*paths, limit)))


def get_job_run_row(job_run_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT * FROM job_runs WHERE id = ?", (job_run_id,)))


def get_run_row(run_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT id, project_id, workspace, job_run_id FROM runs WHERE id = ?", (run_id,)))


def awaiting_approval(project_id: int) -> list[dict[str, Any]]:
    return list_job_runs(project_id=project_id, status="awaiting_approval", limit=200)



# ---- runners, the run queue, leases and backups ----------------------------------------------------

def upsert_runner(name: str, **fields: Any) -> dict[str, Any]:
    fields = {k: (dumps(v) if k == "pools" else v) for k, v in fields.items()}
    fields["last_seen"] = now()
    with connect() as conn:
        row = _one(conn.execute("SELECT id FROM runners WHERE name = ?", (name,)))
        if row:
            sets = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE runners SET {sets} WHERE id = ?", (*fields.values(), row["id"]))
        else:
            data = {"name": name, **fields}
            cols, marks = ", ".join(data), ", ".join("?" for _ in data)
            conn.insert(f"INSERT INTO runners ({cols}) VALUES ({marks})", tuple(data.values()))
    return get_runner(name=name)  # type: ignore[return-value]


def _runner_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["pools"] = json.loads(row.get("pools") or "[]")
        row["disabled"] = bool(row.get("disabled"))
    return row


def get_runner(runner_id: int | None = None, name: str | None = None) -> dict[str, Any] | None:
    with connect() as conn:
        if runner_id is not None:
            return _runner_out(_one(conn.execute("SELECT * FROM runners WHERE id = ?", (runner_id,))))
        return _runner_out(_one(conn.execute("SELECT * FROM runners WHERE name = ?", (name,))))


def list_runners() -> list[dict[str, Any]]:
    with connect() as conn:
        return [_runner_out(r) for r in _rows(conn.execute("SELECT * FROM runners ORDER BY kind, name"))]  # type: ignore[misc]


def update_runner(runner_id: int, **fields: Any) -> None:
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with connect() as conn:
            conn.execute(f"UPDATE runners SET {sets} WHERE id = ?", (*fields.values(), runner_id))


def delete_runner(runner_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM runners WHERE id = ?", (runner_id,))


def enqueue_run(run_id: int, pool: str, payload: str | None, status: str = "queued",
                runner_id: int | None = None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO run_queue (run_id, pool, status, payload, runner_id, queued_at, claimed_at)"
                     " VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (run_id, pool, status, payload, runner_id, now(), now() if runner_id else None))


def claim_run(runner_id: int, pools: list[str]) -> dict[str, Any] | None:
    """Take the oldest queued run of one of these pools; safe with several runners at once."""
    if not pools:
        return None
    marks = ", ".join("?" for _ in pools)
    with connect() as conn:
        for _ in range(5):
            row = _one(conn.execute(f"SELECT run_id FROM run_queue WHERE status = 'queued' AND pool IN ({marks})"
                                    " ORDER BY run_id LIMIT 1", tuple(pools)))
            if not row:
                return None
            cur = conn.execute("UPDATE run_queue SET status = 'claimed', runner_id = ?, claimed_at = ?"
                               " WHERE run_id = ? AND status = 'queued'", (runner_id, now(), row["run_id"]))
            if cur.rowcount == 1:
                return _one(conn.execute("SELECT * FROM run_queue WHERE run_id = ?", (row["run_id"],)))
    return None


def queue_entry(run_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT * FROM run_queue WHERE run_id = ?", (run_id,)))


def update_queue(run_id: int, **fields: Any) -> None:
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        with connect() as conn:
            conn.execute(f"UPDATE run_queue SET {sets} WHERE run_id = ?", (*fields.values(), run_id))


def queue_stats() -> dict[str, dict[str, int]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT pool, status, COUNT(*) AS n FROM run_queue"
                                  " WHERE status IN ('queued', 'claimed') GROUP BY pool, status"))
    out: dict[str, dict[str, int]] = {}
    for r in rows:
        out.setdefault(r["pool"], {"queued": 0, "claimed": 0})[r["status"]] = r["n"]
    return out


def cancel_requests(runner_id: int) -> list[int]:
    with connect() as conn:
        return [r["run_id"] for r in _rows(conn.execute(
            "SELECT run_id FROM run_queue WHERE runner_id = ? AND status = 'claimed' AND cancel_requested = 1",
            (runner_id,)))]


def orphaned_runs(dead_before: str) -> list[dict[str, Any]]:
    """Runs claimed by runners that stopped sending heartbeats."""
    with connect() as conn:
        return _rows(conn.execute(
            "SELECT q.run_id, q.runner_id, r.name FROM run_queue q JOIN runners r ON r.id = q.runner_id"
            " WHERE q.status = 'claimed' AND r.last_seen < ?", (dead_before,)))


def acquire_lease(name: str, holder: str, seconds: int) -> bool:
    """Hold a named lease (e.g. the scheduler) until it expires; True if this holder has it."""
    expires = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")
    with connect() as conn:
        cur = conn.execute("UPDATE leases SET holder = ?, expires_at = ? WHERE name = ? AND (holder = ? OR expires_at < ?)",
                           (holder, expires, name, holder, now()))
        if cur.rowcount == 1:
            return True
        if _one(conn.execute("SELECT name FROM leases WHERE name = ?", (name,))):
            return False
    try:
        with connect() as conn:
            conn.execute("INSERT INTO leases (name, holder, expires_at) VALUES (?, ?, ?)", (name, holder, expires))
        return True
    except db.IntegrityError:
        return False


def bump_counter(key: str, window: int, keep_before: int | None = None) -> int:
    """Add one to a counter shared by every app replica (one row per key and time window); returns the new count."""
    with connect() as conn:
        conn.execute("INSERT INTO rate_counters (key, win, n) VALUES (?, ?, 1)"
                     " ON CONFLICT(key, win) DO UPDATE SET n = rate_counters.n + 1", (key, window))
        row = _one(conn.execute("SELECT n FROM rate_counters WHERE key = ? AND win = ?", (key, window)))
        if keep_before is not None:
            conn.execute("DELETE FROM rate_counters WHERE win < ?", (keep_before,))
    return int(row["n"]) if row else 1


def counter_total(key: str, since_window: int) -> int:
    with connect() as conn:
        row = _one(conn.execute("SELECT COALESCE(SUM(n), 0) AS n FROM rate_counters WHERE key = ? AND win >= ?",
                                (key, since_window)))
    return int(row["n"]) if row else 0


def other_active_job_run(job_id: int, environment_id: int | None, exclude: int | None = None) -> dict[str, Any] | None:
    """A queued or running run of this job in this environment, started by any replica."""
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT id, instance, queued_at, environment_id FROM job_runs WHERE job_id = ? AND status IN ('queued', 'running')",
            (job_id,)))
    for r in rows:
        if r["id"] != exclude and (r.get("environment_id") or 0) == (environment_id or 0):
            return r
    return None


def claim_due_job(job_id: int, old_next: str, new_next: str | None) -> bool:
    """Move a job's next run time on only if nobody else already did, so one due run is started once."""
    with connect() as conn:
        cur = conn.execute("UPDATE jobs SET next_run_at = ? WHERE id = ? AND next_run_at = ?", (new_next, job_id, old_next))
        return cur.rowcount == 1


def lease_holder(name: str) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT * FROM leases WHERE name = ? AND expires_at >= ?", (name, now())))


def stale_job_runs(live_instances: list[str]) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT id, instance, queued_at FROM job_runs WHERE status IN ('queued', 'running')"))
    young = ago(seconds=30)
    return [r for r in rows if r.get("instance") not in live_instances and not (not r.get("instance") and r["queued_at"] > young)]


def add_backup(**fields: Any) -> dict[str, Any]:
    cols, marks = ", ".join(fields), ", ".join("?" for _ in fields)
    with connect() as conn:
        backup_id = conn.insert(f"INSERT INTO backups ({cols}) VALUES ({marks})", tuple(fields.values()))
        return _one(conn.execute("SELECT * FROM backups WHERE id = ?", (backup_id,)))  # type: ignore[return-value]


def list_backups(limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM backups ORDER BY id DESC LIMIT ?", (limit,)))


def update_backup(backup_id: int, **fields: Any) -> None:
    sets = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE backups SET {sets} WHERE id = ?", (*fields.values(), backup_id))


def delete_backup_row(backup_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM backups WHERE id = ?", (backup_id,))



# ---- secrets, alert channels, SLAs ---------------------------------------------------------------

def set_secret(name: str, value: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM secrets WHERE name = ?", (name,))
        conn.execute("INSERT INTO secrets (name, value, updated_at) VALUES (?, ?, ?)", (name, value, now()))


def secrets_with_prefix(prefix: str) -> dict[str, str]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT name, value FROM secrets WHERE name LIKE ? ESCAPE '\\'", (prefix.replace("_", "\\_") + "%",)))
    return {r["name"]: r["value"] for r in rows if r["name"].startswith(prefix)}


def delete_secret(name: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM secrets WHERE name = ?", (name,))


def _channel_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["config"] = json.loads(row.get("config") or "{}")
    return row


def list_channels(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM alert_channels WHERE project_id = ? ORDER BY name", (project_id,)))
    return [_channel_out(r) for r in rows]  # type: ignore[misc]


def get_channel(channel_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _channel_out(_one(conn.execute("SELECT * FROM alert_channels WHERE id = ?", (channel_id,))))


def save_channel(project_id: int, channel_id: int | None, name: str, kind: str, cfg: dict[str, Any]) -> dict[str, Any]:
    with connect() as conn:
        if channel_id:
            conn.execute("UPDATE alert_channels SET name = ?, kind = ?, config = ? WHERE id = ?",
                         (name, kind, dumps(cfg), channel_id))
        else:
            channel_id = conn.insert("INSERT INTO alert_channels (project_id, name, kind, config, created_at)"
                                     " VALUES (?, ?, ?, ?, ?)", (project_id, name, kind, dumps(cfg), now()))
    return get_channel(channel_id)  # type: ignore[return-value]


def delete_channel(channel_id: int) -> None:
    channel = get_channel(channel_id)
    if channel:  # a job or SLA that still named the channel could not be saved again
        for job in list_jobs(channel["project_id"]):
            if channel_id in (job.get("alert_channel_ids") or []):
                update_job(job["id"], alert_channel_ids=[c for c in job["alert_channel_ids"] if c != channel_id])
        for sla in list_slas(channel["project_id"]):
            if channel_id in (sla.get("channel_ids") or []):
                save_sla(channel["project_id"], sla["id"], channel_ids=[c for c in sla["channel_ids"] if c != channel_id])
    with connect() as conn:
        conn.execute("DELETE FROM alert_channels WHERE id = ?", (channel_id,))


_SLA_FIELDS = {"environment_id", "kind", "target", "max_age_minutes", "deadline", "timezone", "channel_ids",
               "enabled", "state", "detail", "checked_at", "changed_at"}


def _sla_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["channel_ids"] = json.loads(row.get("channel_ids") or "[]")
        row["enabled"] = bool(row["enabled"])
    return row


def list_slas(project_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if project_id is None:
            rows = _rows(conn.execute("SELECT * FROM slas ORDER BY id"))
        else:
            rows = _rows(conn.execute("SELECT * FROM slas WHERE project_id = ? ORDER BY id", (project_id,)))
    return [_sla_out(r) for r in rows]  # type: ignore[misc]


def get_sla(sla_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _sla_out(_one(conn.execute("SELECT * FROM slas WHERE id = ?", (sla_id,))))


def save_sla(project_id: int, sla_id: int | None, created_by: str | None = None, **fields: Any) -> dict[str, Any]:
    data = {k: v for k, v in fields.items() if k in _SLA_FIELDS}
    if "channel_ids" in data:
        data["channel_ids"] = dumps(data["channel_ids"] or [])
    if "enabled" in data:
        data["enabled"] = 1 if data["enabled"] else 0
    with connect() as conn:
        if sla_id:
            sets = ", ".join(f"{k} = ?" for k in data)
            conn.execute(f"UPDATE slas SET {sets} WHERE id = ?", (*data.values(), sla_id))
        else:
            data.update(project_id=project_id, created_by=created_by, created_at=now())
            cols, marks = ", ".join(data), ", ".join("?" for _ in data)
            sla_id = conn.insert(f"INSERT INTO slas ({cols}) VALUES ({marks})", tuple(data.values()))
    return get_sla(sla_id)  # type: ignore[return-value]


def delete_sla(sla_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM slas WHERE id = ?", (sla_id,))


def add_alert_event(**fields: Any) -> None:
    fields.setdefault("at", now())
    cols, marks = ", ".join(fields), ", ".join("?" for _ in fields)
    with connect() as conn:
        conn.execute(f"INSERT INTO alert_events ({cols}) VALUES ({marks})", tuple(fields.values()))


def list_alert_events(project_id: int, limit: int = 100) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM alert_events WHERE project_id = ? ORDER BY id DESC LIMIT ?",
                                  (project_id, limit)))


def queue_depth() -> dict[str, int]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT pool, COUNT(*) AS n FROM run_queue WHERE status = 'queued' GROUP BY pool"))
    return {r["pool"]: int(r["n"]) for r in rows}


def last_alert(project_id: int, key: str) -> dict[str, Any] | None:
    with connect() as conn:
        return _one(conn.execute("SELECT * FROM alert_events WHERE project_id = ? AND alert_key = ? AND status = 'sent'"
                                 " ORDER BY id DESC LIMIT 1", (project_id, key)))


def last_node_success(project_id: int, unique_id: str, workspace: str | None) -> str | None:
    """When a node last built successfully (in one workspace, e.g. env:Production)."""
    sql = ("SELECT MAX(COALESCE(n.completed_at, r.finished_at)) AS at FROM run_nodes n JOIN runs r ON r.id = n.run_id"
           " WHERE r.project_id = ? AND n.status IN ('success', 'pass')")
    params: list[Any] = [project_id]
    if "." in unique_id:
        sql += " AND n.unique_id = ?"
        params.append(unique_id)
    else:  # a bare model name
        sql += " AND n.unique_id LIKE ? AND n.resource_type IN ('model', 'snapshot', 'seed')"
        params.append("%." + unique_id)
    if workspace:
        sql += " AND r.workspace = ?"
        params.append(workspace)
    with connect() as conn:
        row = _one(conn.execute(sql, tuple(params)))
    return row["at"] if row else None


# ---- model templates and the business glossary ------------------------------------------------------

def _template_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["test_key"] = bool(row["test_key"])
    return row


def list_templates(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM model_templates WHERE project_id = ? ORDER BY label", (project_id,)))
    return [_template_out(r) for r in rows]  # type: ignore[misc]


def get_template(template_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _template_out(_one(conn.execute("SELECT * FROM model_templates WHERE id = ?", (template_id,))))


def save_template(project_id: int, template_id: int | None, fields: dict[str, Any], by: str | None) -> dict[str, Any]:
    cols = ("label", "description", "sql", "folder", "prefix", "materialized", "test_key")
    values = [fields[c] if c != "test_key" else (1 if fields[c] else 0) for c in cols]
    with connect() as conn:
        if template_id:
            conn.execute(f"UPDATE model_templates SET {', '.join(c + ' = ?' for c in cols)} WHERE id = ?",
                         (*values, template_id))
        else:
            template_id = conn.insert(
                f"INSERT INTO model_templates (project_id, {', '.join(cols)}, created_by, created_at)"
                f" VALUES (?, {', '.join('?' for _ in cols)}, ?, ?)", (project_id, *values, by, now()))
    return get_template(template_id)  # type: ignore[return-value]


def delete_template(template_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM model_templates WHERE id = ?", (template_id,))


def _term_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["synonyms"] = json.loads(row.get("synonyms") or "[]")
        row["links"] = json.loads(row.get("links") or "[]")
        row["related"] = json.loads(row.get("related") or "[]")
    return row


# ---- governance fields set in the app (the steward layer over the YAML) ---------------------

def list_overrides(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM metadata_overrides WHERE project_id = ? ORDER BY kind, key, field",
                                  (project_id,)))


def set_override(project_id: int, kind: str, key: str, field: str, value: str, user: str | None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO metadata_overrides (project_id, kind, key, field, value, updated_by, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(project_id, kind, key, field) DO UPDATE SET "
            "value = excluded.value, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
            (project_id, kind, key, field, value, user, now()))


def clear_override(project_id: int, kind: str, key: str, field: str | None = None) -> int:
    with connect() as conn:
        if field:
            cur = conn.execute("DELETE FROM metadata_overrides WHERE project_id = ? AND kind = ? AND key = ? AND field = ?",
                               (project_id, kind, key, field))
        else:
            cur = conn.execute("DELETE FROM metadata_overrides WHERE project_id = ? AND kind = ? AND key = ?",
                               (project_id, kind, key))
        return cur.rowcount


def list_terms(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM glossary_terms WHERE project_id = ? ORDER BY name", (project_id,)))
    return [_term_out(r) for r in rows]  # type: ignore[misc]


def get_term(term_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _term_out(_one(conn.execute("SELECT * FROM glossary_terms WHERE id = ?", (term_id,))))


_TERM_FIELDS = ("name", "definition", "synonyms", "owner", "domain", "status", "links", "related", "approved_by")


def save_term(project_id: int, term_id: int | None, fields: dict[str, Any], by: str | None) -> dict[str, Any]:
    data = {k: (dumps(v) if k in ("synonyms", "links", "related") else v) for k, v in fields.items() if k in _TERM_FIELDS}
    data["updated_by"], data["updated_at"] = by, now()
    with connect() as conn:
        if term_id:
            conn.execute(f"UPDATE glossary_terms SET {', '.join(k + ' = ?' for k in data)} WHERE id = ?",
                         (*data.values(), term_id))
        else:
            data.update(project_id=project_id, created_by=by, created_at=now())
            term_id = conn.insert(f"INSERT INTO glossary_terms ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})",
                                  tuple(data.values()))
    return get_term(term_id)  # type: ignore[return-value]


def delete_term(term_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM glossary_terms WHERE id = ?", (term_id,))


# ---- governance: decisions on items, and one count a day --------------------------------------------

def list_marks(project_id: int, kind: str) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM governance_marks WHERE project_id = ? AND kind = ? ORDER BY key", (project_id, kind)))


def set_mark(project_id: int, kind: str, key: str, by: str | None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO governance_marks (project_id, kind, key, at, by_user) VALUES (?, ?, ?, ?, ?) "
                     "ON CONFLICT (project_id, kind, key) DO UPDATE SET at = excluded.at, by_user = excluded.by_user",
                     (project_id, kind, key, now(), by))


def clear_mark(project_id: int, kind: str, key: str) -> int:
    with connect() as conn:
        return conn.execute("DELETE FROM governance_marks WHERE project_id = ? AND kind = ? AND key = ?", (project_id, kind, key)).rowcount


def save_progress(project_id: int, environment: str, day: str, counts: dict[str, int]) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO governance_progress (project_id, environment, day, counts) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT (project_id, environment, day) DO UPDATE SET counts = excluded.counts",
                     (project_id, environment, day, dumps(counts)))


def list_progress(project_id: int, environment: str, limit: int = 120) -> list[dict[str, Any]]:
    """Oldest first, the last ``limit`` days."""
    with connect() as conn:
        rows = _rows(conn.execute("SELECT day, counts FROM governance_progress WHERE project_id = ? AND environment = ? "
                                  "ORDER BY day DESC LIMIT ?", (project_id, environment, limit)))
    return [{"day": r["day"], "counts": json.loads(r["counts"])} for r in reversed(rows)]


# ---- saved SQL queries ---------------------------------------------------------------

def _query_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["shared"] = bool(row.get("shared"))
    return row


def list_saved_queries(project_id: int, owner: str | None) -> list[dict[str, Any]]:
    """The caller's own queries plus the ones teammates shared."""
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM saved_queries WHERE project_id = ? AND (shared = 1 OR owner = ?) ORDER BY name",
            (project_id, owner)))
    return [_query_out(r) for r in rows]  # type: ignore[misc]


def get_saved_query(query_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _query_out(_one(conn.execute("SELECT * FROM saved_queries WHERE id = ?", (query_id,))))


def save_query(project_id: int, query_id: int | None, name: str, sql: str, shared: bool,
               owner: str | None) -> dict[str, Any]:
    with connect() as conn:
        if query_id:
            conn.execute("UPDATE saved_queries SET name = ?, sql = ?, shared = ?, updated_at = ? WHERE id = ?",
                         (name, sql, int(shared), now(), query_id))
        else:
            query_id = conn.insert(
                "INSERT INTO saved_queries (project_id, name, sql, shared, owner, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (project_id, name, sql, int(shared), owner, now(), now()))
    return get_saved_query(query_id)  # type: ignore[return-value]


def delete_saved_query(query_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM saved_queries WHERE id = ?", (query_id,))


def audit_by_path(path: str, username: str | None, limit: int = 50) -> list[dict[str, Any]]:
    """Recent audit entries for one route; for one person when ``username`` is given."""
    clause, params = ("AND username = ?", (path, username)) if username else ("", (path,))
    with connect() as conn:
        return _rows(conn.execute(f"SELECT * FROM audit_log WHERE path = ? {clause} ORDER BY id DESC LIMIT ?",
                                  (*params, limit)))


# ---- data profiles and quality snapshots ---------------------------------------------------

def save_profile(project_id: int, unique_id: str, relation: str | None, environment: str | None, row_count: int | None,
                 sample_rows: int | None, sampled: bool, elapsed: float, columns: list[dict[str, Any]],
                 triggered_by: str | None, mode: str | None = None, details: dict[str, Any] | None = None) -> int:
    with connect() as conn:
        pid = conn.insert(
            "INSERT INTO profiles (project_id, unique_id, relation, environment, profiled_at, row_count, sample_rows,"
            " sampled, elapsed, columns, triggered_by, mode, details) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, unique_id, relation, environment, now(), row_count, sample_rows, 1 if sampled else 0,
             elapsed, json.dumps(columns), triggered_by, mode, json.dumps(details) if details else None))
        # keep the last 60 profiles of a node per environment; older ones add nothing to the trend
        conn.execute(
            "DELETE FROM profiles WHERE project_id = ? AND unique_id = ? AND COALESCE(environment, '') = ? AND id NOT IN ("
            "SELECT id FROM profiles WHERE project_id = ? AND unique_id = ? AND COALESCE(environment, '') = ? "
            "ORDER BY id DESC LIMIT 60)",
            (project_id, unique_id, environment or "", project_id, unique_id, environment or ""))
        return pid


def get_profile_state(project_id: int, environment: str, unique_id: str) -> dict[str, Any] | None:
    """What incremental profiling needs to carry on: the watermark and the running totals of each column."""
    with connect() as conn:
        row = _one(conn.execute("SELECT state FROM profile_state WHERE project_id = ? AND environment = ? AND unique_id = ?",
                                (project_id, environment, unique_id)))
    return json.loads(row["state"]) if row else None


def set_profile_state(project_id: int, environment: str, unique_id: str, state: dict[str, Any] | None) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM profile_state WHERE project_id = ? AND environment = ? AND unique_id = ?",
                     (project_id, environment, unique_id))
        if state is not None:
            conn.execute("INSERT INTO profile_state (project_id, environment, unique_id, state, updated_at) VALUES (?, ?, ?, ?, ?)",
                         (project_id, environment, unique_id, json.dumps(state), now()))


def job_run_nodes(job_run_id: int) -> list[dict[str, Any]]:
    """The nodes the dbt steps of a job run touched, with their result."""
    with connect() as conn:
        return _rows(conn.execute(
            "SELECT n.unique_id, n.resource_type, n.status FROM run_nodes n JOIN runs r ON r.id = n.run_id "
            "WHERE r.job_run_id = ?", (job_run_id,)))


def _profile_out(row: dict[str, Any] | None, columns: bool = True) -> dict[str, Any] | None:
    if not row:
        return None
    row["sampled"] = bool(row["sampled"])
    row["columns"] = json.loads(row["columns"] or "[]") if columns else []
    row["details"] = json.loads(row.get("details") or "null") or {}
    row["mode"] = row.get("mode") or "full"
    return row


def list_profiles(project_id: int, unique_id: str, limit: int = 30, environment: str | None = None) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM profiles WHERE project_id = ? AND unique_id = ?", [project_id, unique_id]
    if environment:
        sql, args = sql + " AND environment = ?", args + [environment]
    with connect() as conn:
        rows = _rows(conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)))
    return [_profile_out(r) for r in rows]  # type: ignore[misc]


def recent_profiles(project_id: int, environment: str, limit: int = 2) -> dict[str, list[dict[str, Any]]]:
    """`list_profiles` for every node of an environment in one query, newest first."""
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM profiles WHERE id IN (SELECT id FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY unique_id "
            "ORDER BY id DESC) AS n FROM profiles WHERE project_id = ? AND environment = ?) newest WHERE n <= ?) "
            "ORDER BY id DESC", (project_id, environment, limit)))
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r["unique_id"], []).append(_profile_out(r))  # type: ignore[arg-type]
    return out


def get_profile(profile_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _profile_out(_one(conn.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,))))


def latest_profiles(project_id: int, environment: str | None = None) -> dict[str, dict[str, Any]]:
    """The newest profile of every node (without per-column detail)."""
    inner, args = "SELECT MAX(id) FROM profiles WHERE project_id = ?", [project_id]
    if environment:
        inner, args = inner + " AND environment = ?", args + [environment]
    with connect() as conn:  # the newest row of each node only: the history can be long and each row holds column JSON
        rows = _rows(conn.execute(
            f"SELECT * FROM profiles WHERE id IN ({inner} GROUP BY unique_id, COALESCE(environment, '')) ORDER BY id DESC",
            tuple(args)))
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(r["unique_id"], _profile_out(r))  # type: ignore[arg-type]
    return out


def _qday(day: str, environment: str | None) -> str:
    # the trend is kept per environment; Development keeps the plain day so old rows stay valid
    return day if not environment or environment == "Development" else f"{day}@{environment}"


def save_quality_snapshot(project_id: int, day: str, score: float, detail: dict[str, Any],
                          environment: str | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO quality_snapshots (project_id, day, score, detail) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(project_id, day) DO UPDATE SET score = excluded.score, detail = excluded.detail",
            (project_id, _qday(day, environment), score, json.dumps(detail)))


def list_quality_snapshots(project_id: int, days: int = 90, environment: str | None = None) -> list[dict[str, Any]]:
    since = ago(days=days)[:10]
    suffix = _qday("", environment)  # '' for Development, '@Name' for another
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM quality_snapshots WHERE project_id = ? AND substr(day, 1, 10) >= ? ORDER BY day",
            (project_id, since)))
    rows = [r for r in rows if r["day"][10:] == suffix]
    for r in rows:
        r["day"] = r["day"][:10]
        r["detail"] = json.loads(r["detail"] or "{}")
    return rows


def save_health_snapshot(project_id: int, environment: str, day: str, counts: dict[str, Any],
                         entities: dict[str, str]) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO health_snapshots (project_id, environment, day, counts, entities) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(project_id, environment, day) DO UPDATE SET counts = excluded.counts, "
            "entities = excluded.entities",
            (project_id, environment, day, json.dumps(counts), json.dumps(entities)))


def list_health_snapshots(project_id: int, environment: str, days: int = 30) -> list[dict[str, Any]]:
    since = ago(days=days)[:10]
    with connect() as conn:
        rows = _rows(conn.execute(
            "SELECT * FROM health_snapshots WHERE project_id = ? AND environment = ? AND day >= ? ORDER BY day",
            (project_id, environment, since)))
    for r in rows:
        r["counts"] = json.loads(r["counts"] or "{}")
        r["entities"] = json.loads(r["entities"] or "{}")
    return rows


# ---- monitor: open issues with who has picked them up ---------------------------------------

def monitor_records(project_id: int, environment: str) -> dict[str, dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM monitor_issues WHERE project_id = ? AND environment = ?",
                                  (project_id, environment)))
    return {r["key"]: r for r in rows}


def monitor_open(project_id: int, environment: str, key: str, title: str, since: str) -> None:
    """The issue is present now. A new one starts at `since`; one that had been resolved starts over."""
    at = now()
    with connect() as conn:
        row = _one(conn.execute("SELECT id, resolved_at FROM monitor_issues WHERE project_id = ? AND environment = ?"
                                " AND key = ?", (project_id, environment, key)))
        if not row:
            conn.execute("INSERT INTO monitor_issues (project_id, environment, key, title, first_seen, last_seen, opened_at)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?)", (project_id, environment, key, title, since, at, at))
        elif row["resolved_at"]:
            conn.execute("UPDATE monitor_issues SET title = ?, first_seen = ?, last_seen = ?, resolved_at = NULL,"
                         " acknowledged_by = NULL, acknowledged_at = NULL, assignee = NULL, assigned_by = NULL,"
                         " note = NULL WHERE id = ?", (title, since, at, row["id"]))
        else:
            conn.execute("UPDATE monitor_issues SET title = ?, last_seen = ? WHERE id = ?", (title, at, row["id"]))


def monitor_resolve(project_id: int, environment: str, live_keys: set[str]) -> list[dict[str, Any]]:
    """Close the issues that are no longer live. Returns the records closed by this call."""
    closed = []
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM monitor_issues WHERE project_id = ? AND environment = ?"
                                  " AND resolved_at IS NULL", (project_id, environment)))
        for r in rows:
            if r["key"] not in live_keys:
                at = now()
                conn.execute("UPDATE monitor_issues SET resolved_at = ? WHERE id = ?", (at, r["id"]))
                closed.append({**r, "resolved_at": at})
    return closed


def monitor_update(project_id: int, environment: str, key: str, title: str, since: str, **fields: Any) -> dict[str, Any]:
    """Acknowledge, assign or note an issue, creating its record when it has none yet."""
    monitor_open(project_id, environment, key, title, since)
    allowed = {"acknowledged_by", "acknowledged_at", "assignee", "assigned_by", "note", "status", "severity_override",
               "notified_at", "escalated_at", "oncall", "schedule_id"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if sets:
        with connect() as conn:
            conn.execute(f"UPDATE monitor_issues SET {', '.join(f'{k} = ?' for k in sets)}"
                         " WHERE project_id = ? AND environment = ? AND key = ?",
                         (*sets.values(), project_id, environment, key))
    return monitor_records(project_id, environment)[key]


def monitor_event(project_id: int, environment: str, key: str, kind: str, text: str, actor: str | None = None) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO monitor_events (project_id, environment, key, at, actor, kind, text) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (project_id, environment, key, now(), actor, kind, text[:500]))


def monitor_events(project_id: int, environment: str, since: str) -> dict[str, list[dict[str, Any]]]:
    """Timeline entries since `since`, per issue key, oldest first."""
    with connect() as conn:
        rows = _rows(conn.execute("SELECT key, at, actor, kind, text FROM monitor_events WHERE project_id = ?"
                                  " AND environment = ? AND at >= ? ORDER BY id", (project_id, environment, since)))
    out: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        out.setdefault(r.pop("key"), []).append(r)
    return out


def monitor_resolved_since(project_id: int, environment: str, since: str) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM monitor_issues WHERE project_id = ? AND environment = ?"
                                  " AND resolved_at IS NOT NULL AND resolved_at >= ?", (project_id, environment, since)))


def _schedule_out(row: dict[str, Any]) -> dict[str, Any]:
    for k in ("match", "members", "channel_ids"):
        row[k] = json.loads(row.get(k) or ("{}" if k == "match" else "[]"))
    return row


def list_oncall(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        return [_schedule_out(r) for r in _rows(conn.execute(
            "SELECT * FROM oncall_schedules WHERE project_id = ? ORDER BY id", (project_id,)))]


def save_oncall(project_id: int, schedule_id: int | None, **f: Any) -> dict[str, Any]:
    vals = {"name": f["name"], "match": json.dumps(f.get("match") or {}), "members": json.dumps(f.get("members") or []),
            "rotation_days": int(f.get("rotation_days") or 7), "start_date": f.get("start_date") or now()[:10],
            "escalate_minutes": int(f.get("escalate_minutes") or 60), "channel_ids": json.dumps(f.get("channel_ids") or [])}
    with connect() as conn:
        if schedule_id:
            conn.execute(f"UPDATE oncall_schedules SET {', '.join(f'{k} = ?' for k in vals)} WHERE id = ? AND project_id = ?",
                         (*vals.values(), schedule_id, project_id))
            new = schedule_id
        else:
            new = conn.insert("INSERT INTO oncall_schedules (project_id, name, match, members, rotation_days, start_date,"
                              " escalate_minutes, channel_ids, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                              (project_id, *vals.values(), now()))
        row = _one(conn.execute("SELECT * FROM oncall_schedules WHERE id = ? AND project_id = ?", (new, project_id)))
    return _schedule_out(row) if row else {}


def delete_oncall(project_id: int, schedule_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM oncall_schedules WHERE id = ? AND project_id = ?", (schedule_id, project_id))


def save_target_day(project_id: int, environment: str, target: str, day: str, status: str, met: int, total: int) -> None:
    with connect() as conn:
        conn.execute("INSERT INTO target_days (project_id, environment, target, day, status, met, total) VALUES (?, ?, ?, ?, ?, ?, ?)"
                     " ON CONFLICT(project_id, environment, target, day) DO UPDATE SET status = excluded.status,"
                     " met = excluded.met, total = excluded.total", (project_id, environment, target, day, status, met, total))


def list_target_days(project_id: int, environment: str, days: int = 90) -> list[dict[str, Any]]:
    since = ago(days=days)[:10]
    with connect() as conn:
        return _rows(conn.execute("SELECT target, day, status, met, total FROM target_days WHERE project_id = ?"
                                  " AND environment = ? AND day >= ? ORDER BY day", (project_id, environment, since)))


# ---- data contracts: check history, consumers and saved versions ---------------------------

def _check_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["summary"] = json.loads(row.get("summary") or "{}")
        row["results"] = json.loads(row.get("results") or "[]")
    return row


def save_contract_check(project_id: int, contract: str, version: str | None, environment: str | None, status: str,
                        summary: dict[str, Any], results: list[dict[str, Any]], trigger: str | None) -> dict[str, Any]:
    with connect() as conn:
        cid = conn.insert(
            "INSERT INTO contract_checks (project_id, contract, version, environment, status, summary, results,"
            " trigger_name, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, contract, version, environment, status, json.dumps(summary), json.dumps(results), trigger, now()))
        conn.execute(
            "DELETE FROM contract_checks WHERE project_id = ? AND contract = ? AND id NOT IN ("
            "SELECT id FROM contract_checks WHERE project_id = ? AND contract = ? ORDER BY id DESC LIMIT 200)",
            (project_id, contract, project_id, contract))
        return _check_out(_one(conn.execute("SELECT * FROM contract_checks WHERE id = ?", (cid,))))  # type: ignore[return-value]


def list_contract_checks(project_id: int, contract: str, environment: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM contract_checks WHERE project_id = ? AND contract = ?", [project_id, contract]
    if environment:
        sql, args = sql + " AND environment = ?", args + [environment]
    with connect() as conn:
        rows = _rows(conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)))
    return [_check_out(r) for r in rows]  # type: ignore[misc]


def latest_contract_checks(project_id: int, environment: str | None = None) -> dict[str, dict[str, Any]]:
    sql, args = "SELECT * FROM contract_checks WHERE project_id = ?", [project_id]
    if environment:
        sql, args = sql + " AND environment = ?", args + [environment]
    with connect() as conn:
        rows = _rows(conn.execute(sql + " ORDER BY id DESC LIMIT 5000", tuple(args)))
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(r["contract"], _check_out(r))  # type: ignore[arg-type]
    return out


def delete_contract_data(project_id: int, contract: str) -> None:
    with connect() as conn:
        for table in ("contract_checks", "contract_consumers", "contract_versions"):
            conn.execute(f"DELETE FROM {table} WHERE project_id = ? AND contract = ?", (project_id, contract))


# ---- usage analytics and deprecations ----------------------------------------------------------

def add_usage(project_id: int, environment: str, uid: str, day: str, source: str, username: str, queries: int,
              at: str | None = None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO usage_daily (project_id, environment, uid, day, source, username, queries, last_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(project_id, environment, uid, day, source, username)"
            " DO UPDATE SET queries = usage_daily.queries + excluded.queries, last_at = excluded.last_at",
            (project_id, environment or "", uid, day, source, username or "", queries, at))


def usage_rows(project_id: int, environment: str, since_day: str) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute(
            "SELECT uid, day, source, username, queries, last_at FROM usage_daily "
            "WHERE project_id = ? AND environment = ? AND day >= ?", (project_id, environment or "", since_day)))


def usage_first_day(project_id: int, environment: str) -> str | None:
    with connect() as conn:
        row = _one(conn.execute("SELECT MIN(day) AS first_day FROM usage_daily WHERE project_id = ? AND environment = ?",
                                (project_id, environment or "")))
        return row["first_day"] if row else None


def prune_usage(days: int) -> None:
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    with connect() as conn:
        conn.execute("DELETE FROM usage_daily WHERE day < ?", (cutoff,))


def _dep_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["notified"] = json.loads(row.get("notified") or "[]")
        row["acks"] = json.loads(row.get("acks") or "[]")
    return row


def list_deprecations(project_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        return [_dep_out(r) for r in _rows(conn.execute(
            "SELECT * FROM deprecations WHERE project_id = ? ORDER BY id DESC", (project_id,)))]


def get_deprecation(dep_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _dep_out(_one(conn.execute("SELECT * FROM deprecations WHERE id = ?", (dep_id,))))


def add_deprecation(project_id: int, uid: str, name: str, remove_after: str | None, replaced_by: str | None,
                    reason: str | None, by: str | None, notified: list[Any]) -> dict[str, Any]:
    with connect() as conn:
        new_id = conn.insert(
            "INSERT INTO deprecations (project_id, uid, name, remove_after, replaced_by, reason, announced_by, announced_at, notified)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, uid, name, remove_after, replaced_by, reason, by, now(), json.dumps(notified)))
    return get_deprecation(new_id)  # type: ignore[return-value]


def update_deprecation(dep_id: int, **fields: Any) -> dict[str, Any] | None:
    allowed = {"status", "remove_after", "replaced_by", "reason", "notified", "acks", "closed_at"}
    sets, args = [], []
    for k, v in fields.items():
        if k in allowed:
            sets.append(f"{k} = ?")
            args.append(json.dumps(v) if k in ("notified", "acks") else v)
    if sets:
        with connect() as conn:
            conn.execute(f"UPDATE deprecations SET {', '.join(sets)} WHERE id = ?", (*args, dep_id))
    return get_deprecation(dep_id)


def _consumer_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["uses"] = json.loads(row.get("uses") or "[]")
    return row


def list_consumers(project_id: int, contract: str | None = None) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM contract_consumers WHERE project_id = ?", [project_id]
    if contract:
        sql, args = sql + " AND contract = ?", args + [contract]
    with connect() as conn:
        rows = _rows(conn.execute(sql + " ORDER BY consumer", tuple(args)))
    return [_consumer_out(r) for r in rows]  # type: ignore[misc]


def get_consumer(consumer_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _consumer_out(_one(conn.execute("SELECT * FROM contract_consumers WHERE id = ?", (consumer_id,))))


_CONSUMER_FIELDS = ("consumer", "team", "contact", "kind", "uses", "version_pin", "acknowledged_version", "note")


def save_consumer(project_id: int, contract: str, consumer_id: int | None, fields: dict[str, Any],
                  by: str | None) -> dict[str, Any]:
    data = {k: (dumps(v) if k == "uses" else v) for k, v in fields.items() if k in _CONSUMER_FIELDS}
    data["updated_at"] = now()
    with connect() as conn:
        if consumer_id:
            conn.execute(f"UPDATE contract_consumers SET {', '.join(k + ' = ?' for k in data)} WHERE id = ?",
                         (*data.values(), consumer_id))
        else:
            data.update(project_id=project_id, contract=contract, created_by=by, created_at=now())
            consumer_id = conn.insert(
                f"INSERT INTO contract_consumers ({', '.join(data)}) VALUES ({', '.join('?' for _ in data)})",
                tuple(data.values()))
    return get_consumer(consumer_id)  # type: ignore[return-value]


def delete_consumer(consumer_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM contract_consumers WHERE id = ?", (consumer_id,))


def add_contract_version(project_id: int, contract: str, version: str, content: str, summary: str | None,
                         by: str | None) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO contract_versions (project_id, contract, version, content, change_summary, saved_by, saved_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)", (project_id, contract, version, content, summary, by, now()))


def list_contract_versions(project_id: int, contract: str, limit: int = 50) -> list[dict[str, Any]]:
    with connect() as conn:
        return _rows(conn.execute("SELECT * FROM contract_versions WHERE project_id = ? AND contract = ? "
                                  "ORDER BY id DESC LIMIT ?", (project_id, contract, limit)))


# ---- BI tools and the dashboards synced from them ---------------------------------------------------

def _bi_conn_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["config"] = json.loads(row.get("config") or "{}")
    return row


def list_bi_connections(project_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if project_id is None:
            rows = _rows(conn.execute("SELECT * FROM bi_connections ORDER BY id"))
        else:
            rows = _rows(conn.execute("SELECT * FROM bi_connections WHERE project_id = ? ORDER BY name", (project_id,)))
    return [_bi_conn_out(r) for r in rows]  # type: ignore[misc]


def get_bi_connection(conn_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _bi_conn_out(_one(conn.execute("SELECT * FROM bi_connections WHERE id = ?", (conn_id,))))


def save_bi_connection(project_id: int, conn_id: int | None, name: str, kind: str, cfg: dict[str, Any],
                       sync_minutes: int) -> dict[str, Any]:
    with connect() as conn:
        if conn_id:
            conn.execute("UPDATE bi_connections SET name = ?, kind = ?, config = ?, sync_minutes = ? WHERE id = ?",
                         (name, kind, dumps(cfg), sync_minutes, conn_id))
        else:
            conn_id = conn.insert("INSERT INTO bi_connections (project_id, name, kind, config, sync_minutes, created_at)"
                                  " VALUES (?, ?, ?, ?, ?, ?)", (project_id, name, kind, dumps(cfg), sync_minutes, now()))
    return get_bi_connection(conn_id)  # type: ignore[return-value]


def update_bi_connection(conn_id: int, **fields: Any) -> None:
    keys = [k for k in fields if k in ("last_sync_at", "last_status", "last_error")]
    if keys:
        with connect() as conn:
            conn.execute(f"UPDATE bi_connections SET {', '.join(k + ' = ?' for k in keys)} WHERE id = ?",
                         [fields[k] for k in keys] + [conn_id])


def delete_bi_connection(conn_id: int) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM bi_dashboards WHERE connection_id = ?", (conn_id,))
        conn.execute("DELETE FROM bi_connections WHERE id = ?", (conn_id,))


def _bi_dash_out(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row:
        row["charts"] = json.loads(row.get("charts") or "[]")
    return row


def replace_bi_dashboards(conn_id: int, project_id: int, items: list[dict[str, Any]]) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM bi_dashboards WHERE connection_id = ?", (conn_id,))
        for d in items:
            conn.execute(
                "INSERT INTO bi_dashboards (connection_id, project_id, external_id, name, url, owner, folder,"
                " description, kind, granularity, charts, synced_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (conn_id, project_id, str(d["external_id"]), d["name"], d.get("url"), d.get("owner"), d.get("folder"),
                 d.get("description"), d.get("kind") or "dashboard", d.get("granularity") or "column",
                 dumps(d.get("charts") or []), now()))


def list_bi_dashboards(project_id: int, conn_id: int | None = None) -> list[dict[str, Any]]:
    with connect() as conn:
        if conn_id:
            rows = _rows(conn.execute("SELECT * FROM bi_dashboards WHERE project_id = ? AND connection_id = ?"
                                      " ORDER BY name", (project_id, conn_id)))
        else:
            rows = _rows(conn.execute("SELECT * FROM bi_dashboards WHERE project_id = ? ORDER BY name", (project_id,)))
    return [_bi_dash_out(r) for r in rows]  # type: ignore[misc]


def get_bi_dashboard(dash_id: int) -> dict[str, Any] | None:
    with connect() as conn:
        return _bi_dash_out(_one(conn.execute("SELECT * FROM bi_dashboards WHERE id = ?", (dash_id,))))


# ---- reports: access set by an admin in one environment, and favourites -----------------------------

def report_access(environment_id: int) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = _rows(conn.execute("SELECT * FROM report_access WHERE environment_id = ? ORDER BY kind, path", (environment_id,)))
    return [{**r, "inherit": bool(r["inherit"]), "viewers": json.loads(r["viewers"])} for r in rows]


def set_report_access(project_id: int, environment_id: int, kind: str, path: str, inherit: bool,
                      viewers: list[str] | None, by: str | None) -> None:
    """None removes it: the file in git decides again."""
    with connect() as conn:
        conn.execute("DELETE FROM report_access WHERE environment_id = ? AND kind = ? AND path = ?", (environment_id, kind, path))
        if viewers is not None:
            conn.execute("INSERT INTO report_access (project_id, environment_id, kind, path, inherit, viewers, updated_by, updated_at)"
                         " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (project_id, environment_id, kind, path, int(inherit), json.dumps(viewers), by, now()))


def report_moved(project_id: int, kind: str, old: str, new: str) -> None:
    """A page or folder has a new address in Development. The other environments follow when it is merged there, so
    what an admin set, and who starred it, is kept under both addresses."""
    with connect() as conn:
        for r in _rows(conn.execute("SELECT * FROM report_access WHERE project_id = ?", (project_id,))):
            if (r["kind"], r["path"]) == (kind, old) or (kind == "folder" and r["path"].startswith(old + "/")):
                path = new + r["path"][len(old):]
                conn.execute("DELETE FROM report_access WHERE environment_id = ? AND kind = ? AND path = ?", (r["environment_id"], r["kind"], path))
                conn.execute("INSERT INTO report_access (project_id, environment_id, kind, path, inherit, viewers, updated_by, updated_at)"
                             " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                             (project_id, r["environment_id"], r["kind"], path, r["inherit"], r["viewers"], r["updated_by"], r["updated_at"]))
        for r in _rows(conn.execute("SELECT * FROM report_stars WHERE project_id = ?", (project_id,))):
            low = r["slug"].lower()
            if (kind == "page" and low == old) or (kind == "folder" and low.startswith(old + "/")):
                slug = new + r["slug"][len(old):]
                conn.execute("DELETE FROM report_stars WHERE project_id = ? AND user_id = ? AND slug = ?", (project_id, r["user_id"], slug))
                conn.execute("INSERT INTO report_stars (project_id, user_id, slug) VALUES (?, ?, ?)", (project_id, r["user_id"], slug))


def report_stars(project_id: int, user_id: int) -> list[str]:
    with connect() as conn:
        return [r["slug"] for r in _rows(conn.execute("SELECT slug FROM report_stars WHERE project_id = ? AND user_id = ? ORDER BY slug",
                                                      (project_id, user_id)))]


def star_report(project_id: int, user_id: int, slug: str, on: bool) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM report_stars WHERE project_id = ? AND user_id = ? AND slug = ?", (project_id, user_id, slug))
        if on:
            conn.execute("INSERT INTO report_stars (project_id, user_id, slug) VALUES (?, ?, ?)", (project_id, user_id, slug))
