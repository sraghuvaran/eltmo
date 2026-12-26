"""Export a project's jobs as Apache Airflow DAGs.

Two styles:

* ``cosmos``: each job becomes an Airflow DAG built with Astronomer Cosmos, so every dbt
  model and test shows up as its own Airflow task. Airflow runs dbt itself.
* ``api``: each job becomes a small Airflow DAG that asks Eltmo to run the job and
  waits for it. Eltmo keeps running dbt; Airflow only orchestrates.

Jobs that depend on other jobs are wired with Airflow assets (datasets in Airflow 2), so
the DAG of jobs carries over. All values are written with repr(), never pasted as code.
"""
from __future__ import annotations

import re
import shlex
from typing import Any

from . import artifacts, config, store

HEADER = '''"""Airflow DAGs for the dbt project {project!r}, exported from Eltmo.

Style: {style}. Generated {generated}; re-export after changing jobs in Eltmo.
{extra}"""
from __future__ import annotations

import os
from datetime import timedelta

import pendulum

try:  # Airflow 3
    from airflow.sdk import DAG, Asset
except ImportError:  # Airflow 2.4+
    from airflow import DAG
    from airflow.datasets import Dataset as Asset
'''

COSMOS_IMPORTS = '''
try:  # Airflow 3 (standard provider)
    from airflow.providers.standard.operators.bash import BashOperator
    from airflow.providers.standard.operators.empty import EmptyOperator
except ImportError:  # Airflow 2
    from airflow.operators.bash import BashOperator
    from airflow.operators.empty import EmptyOperator
from cosmos import DbtTaskGroup, ExecutionConfig, ProfileConfig, ProjectConfig, RenderConfig
from cosmos.constants import TestBehavior

# Where the dbt project and its profiles.yml live on the Airflow workers.
DBT_PROJECT_PATH = os.environ.get({env_project!r}, {default_project!r})
DBT_PROFILES_YML = os.environ.get({env_profiles!r}, os.path.join(DBT_PROJECT_PATH, "profiles.yml"))
DBT_EXECUTABLE = os.environ.get("DBT_EXECUTABLE_PATH", {executable!r})

PROJECT_CONFIG = ProjectConfig(DBT_PROJECT_PATH)
EXECUTION_CONFIG = ExecutionConfig(dbt_executable_path=DBT_EXECUTABLE)
'''

API_IMPORTS = '''
import json
import time
import urllib.request

try:  # Airflow 3 (standard provider)
    from airflow.providers.standard.operators.python import PythonOperator
except ImportError:  # Airflow 2
    from airflow.operators.python import PythonOperator

# Set these as environment variables (or swap in an Airflow Connection) on the workers.
ELTMO_URL = os.environ.get("ELTMO_URL", {url!r}).rstrip("/")
ELTMO_TOKEN_ENV = "ELTMO_TOKEN"  # an API token of an Eltmo developer or admin


def _call(method, path, body=None):
    req = urllib.request.Request(
        ELTMO_URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={{"Authorization": "Bearer " + os.environ[ELTMO_TOKEN_ENV], "Content-Type": "application/json"}},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode())


def run_studio_job(job_id, poll_seconds=15, **_):
    job_run = _call("POST", f"/api/jobs/{{job_id}}/trigger", {{"wait_downstream": False}})
    print("Eltmo job run", job_run["id"], ELTMO_URL + job_run.get("url", ""))
    while job_run["status"] in ("queued", "running"):
        time.sleep(poll_seconds)
        job_run = _call("GET", f"/api/job-runs/{{job_run['id']}}")
    if job_run["status"] != "success":
        raise RuntimeError(f"Eltmo job run {{job_run['id']}} ended {{job_run['status']}}: {{job_run.get('error')}}")
'''


def _ident(text: str) -> str:
    out = re.sub(r"[^0-9a-zA-Z_]+", "_", text).strip("_").lower()
    return out or "job"


def _asset(project: dict[str, Any], job: dict[str, Any]) -> str:
    return f"eltmo://project/{project['id']}/job/{job['id']}"


def _schedule(job: dict[str, Any], project: dict[str, Any], by_id: dict[int, dict]) -> str:
    if job["depends_on"]:
        assets = ", ".join(f"Asset({_asset({'id': by_id[d]['project_id']}, by_id[d])!r})"
                           for d in job["depends_on"] if d in by_id)
        return f"[{assets}]"
    return repr(job["schedule"]) if job.get("schedule") and job.get("enabled") else "None"


def _profile(project: dict[str, Any]) -> str:
    return (artifacts.project_file(project["path"]) or {}).get("profile") or "default"


def export(project: dict[str, Any], style: str = "cosmos", job_id: int | None = None) -> str:
    if style not in ("cosmos", "api"):
        raise ValueError("style must be cosmos or api")
    jobs = [j for j in store.list_jobs(project["id"]) if job_id is None or j["id"] == job_id]
    if not jobs:
        raise ValueError("This project has no jobs to export yet")
    by_id = {j["id"]: j for j in store.list_jobs()}
    slug = _ident(project["name"]).upper()
    extra = ("Requires astronomer-cosmos (pip install astronomer-cosmos) and dbt on the workers.\n"
             if style == "cosmos" else "Requires only Airflow; dbt keeps running in Eltmo.\n")
    parts = [HEADER.format(project=project["name"], style=style, generated=store.now(), extra=extra)]
    if style == "cosmos":
        parts.append(COSMOS_IMPORTS.format(
            env_project=f"DBT_PROJECT_PATH_{slug}", default_project=f"/usr/local/airflow/dbt/{_ident(project['name'])}",
            env_profiles=f"DBT_PROFILES_YML_{slug}",
            executable="dbt"))
    else:
        parts.append(API_IMPORTS.format(url=config.public_url()))
    for job in jobs:
        parts.append(_cosmos_dag(project, job, by_id) if style == "cosmos" else _api_dag(project, job, by_id))
    return "\n".join(parts)


def _dag_header(project: dict[str, Any], job: dict[str, Any], by_id: dict[int, dict]) -> list[str]:
    dag_id = f"dbt_{_ident(project['name'])}__{_ident(job['name'])}"
    tags = ["dbt", "eltmo", project["name"]]
    return [
        "",
        f"# ---- job #{job['id']}: {job['name']!r}",
        "with DAG(",
        f"    dag_id={dag_id!r},",
        f"    description={(job.get('description') or job['name'])!r},",
        f"    schedule={_schedule(job, project, by_id)},",
        f"    start_date=pendulum.datetime(2024, 1, 1, tz={job.get('timezone') or 'UTC'!r}),",
        "    catchup=False,",
        "    max_active_runs=1,",
        f"    tags={tags!r},",
        f"    default_args={{'retries': {int(job.get('retries') or 0)}, "
        f"'retry_delay': timedelta(seconds={int(job.get('retry_delay') or 60)})}},",
        *([f"    dagrun_timeout=timedelta(minutes={int(job['timeout_minutes'])}),"] if job.get("timeout_minutes") else []),
        ") as dag:",
    ]


def _cosmos_dag(project: dict[str, Any], job: dict[str, Any], by_id: dict[int, dict]) -> str:
    lines = _dag_header(project, job, by_id)
    target = job.get("target") or project.get("target") or "dev"
    lines.append(f"    profile_config = ProfileConfig(profile_name={_profile(project)!r}, target_name={target!r}, "
                 "profiles_yml_filepath=DBT_PROFILES_YML)")
    names = []
    for i, step in enumerate(job["steps"], 1):
        cmd = step["command"]
        name = f"step_{i}_{_ident(cmd)}"
        names.append(name)
        if cmd == "dlt":  # a dlt pipeline in the project's ingest/ folder, before dbt
            name = names[-1] = f"step_{i}_dlt_{_ident(step.get('pipeline') or '')}"
            lines += [
                "    # dlt reads its destination from DESTINATION_TYPE and DESTINATION__<TYPE>__CREDENTIALS",
                "    # (and source secrets such as SOURCES__...): set them on the Airflow workers.",
                f"    {name} = BashOperator(",
                f"        task_id={name!r},",
                f"        bash_command={'python -u ' + (step.get('pipeline') or '') + '.py'!r},",
                "        cwd=os.path.join(DBT_PROJECT_PATH, 'ingest'),",
                "        append_env=True,",
                "    )",
            ]
            continue
        select = (step.get("select") or "").split()
        exclude = (step.get("exclude") or "").split()
        operator_args: dict[str, Any] = {}
        if step.get("full_refresh"):
            operator_args["full_refresh"] = True
        if step.get("vars"):
            operator_args["vars"] = step["vars"]
        if cmd in ("build", "run", "seed", "snapshot"):
            behavior = "TestBehavior.AFTER_EACH" if cmd == "build" else "TestBehavior.NONE"
            lines += [
                f"    {name} = DbtTaskGroup(",
                f"        group_id={name!r},",
                "        project_config=PROJECT_CONFIG,",
                "        profile_config=profile_config,",
                "        execution_config=EXECUTION_CONFIG,",
                f"        render_config=RenderConfig(select={select!r}, exclude={exclude!r}, test_behavior={behavior}),",
                f"        operator_args={operator_args!r},",
                "    )",
            ]
        else:  # test, deps, source freshness, docs generate...: one dbt command
            args = [*cmd.split()]
            if select:
                args += ["--select", *select]
            if exclude:
                args += ["--exclude", *exclude]
            if cmd not in ("deps", "clean"):
                args += ["--target", target]
            if step.get("vars") and cmd not in ("deps", "clean"):
                args += ["--vars", step["vars"]]
            command = '"$DBT_EXECUTABLE" ' + shlex.join(args) + ' --profiles-dir "$(dirname "$DBT_PROFILES_YML")"'
            lines += [
                f"    {name} = BashOperator(",
                f"        task_id={name!r},",
                f"        bash_command={command!r},",
                "        cwd=DBT_PROJECT_PATH,",
                "        env={'DBT_EXECUTABLE': DBT_EXECUTABLE, 'DBT_PROFILES_YML': DBT_PROFILES_YML},",
                "        append_env=True,",
                "    )",
            ]
    lines += [f"    done = EmptyOperator(task_id='done', outlets=[Asset({_asset(project, job)!r})])",
              "    " + " >> ".join([*names, "done"])]
    return "\n".join(lines) + "\n"


def _api_dag(project: dict[str, Any], job: dict[str, Any], by_id: dict[int, dict]) -> str:
    lines = _dag_header(project, job, by_id)
    lines += [
        "    PythonOperator(",
        "        task_id='run_eltmo_job',",
        "        python_callable=run_studio_job,",
        f"        op_kwargs={{'job_id': {int(job['id'])}}},",
        f"        outlets=[Asset({_asset(project, job)!r})],",
        "    )",
    ]
    return "\n".join(lines) + "\n"
