"""Run each queued dbt or dlt run in its own Kubernetes pod.

A runner started with ``--executor kubernetes`` (or ELTMO_RUNNER_EXECUTOR=kubernetes) still
claims runs from the queue and sends heartbeats, but instead of starting dbt itself it creates a
Kubernetes Job for each run. The Job's pod runs ``python -m app.worker --run-one <run id>``: it
reads the claimed run from the app database, runs it and writes the log and result back, exactly
as a runner would. CPU and memory limits, node selectors and tolerations come from a Job
template (the Helm chart renders it per runner pool), so one heavy run can't starve the others.

The runner watches its Jobs. When a pod ends without finishing its run (for example it was
OOMKilled or evicted), the runner marks the run failed and says why in the run's log.

Only the Python standard library is used to talk to the Kubernetes API, with the pod's service
account; the account needs create/get/delete on jobs and get/list on pods in its namespace.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import secrets
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import config, store

log = logging.getLogger("eltmo.k8s")
SA_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")
POLL = 5                 # seconds between Job status checks
CANCEL_GRACE = 60        # after a cancel request, delete the Job if the pod hasn't stopped by then
_keys: dict[str, int] = {}  # project folder -> run id, so two pods never share a checkout


class KubeError(RuntimeError):
    pass


# ---- a minimal Kubernetes API client ------------------------------------------------------------

def namespace() -> str:
    ns = config.env("ELTMO_K8S_NAMESPACE")
    if ns:
        return ns
    try:
        return (SA_DIR / "namespace").read_text().strip()
    except OSError:
        return "default"


def _api(method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    host = os.environ.get("KUBERNETES_SERVICE_HOST")
    port = os.environ.get("KUBERNETES_SERVICE_PORT", "443")
    if not host:
        raise KubeError("Not running inside Kubernetes (KUBERNETES_SERVICE_HOST is not set)")
    token = (SA_DIR / "token").read_text().strip()  # re-read: projected tokens rotate
    ctx = ssl.create_default_context(cafile=str(SA_DIR / "ca.crt"))
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"https://{host}:{port}{path}", data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/json",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=30) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:500]
        raise KubeError(f"Kubernetes API {method} {path}: {exc.code} {detail}") from exc


def create_job(ns: str, body: dict[str, Any]) -> dict[str, Any]:
    return _api("POST", f"/apis/batch/v1/namespaces/{ns}/jobs", body)


def get_job(ns: str, name: str) -> dict[str, Any] | None:
    try:
        return _api("GET", f"/apis/batch/v1/namespaces/{ns}/jobs/{name}")
    except KubeError as exc:
        if " 404 " in str(exc):
            return None
        raise


def delete_job(ns: str, name: str) -> None:
    try:
        _api("DELETE", f"/apis/batch/v1/namespaces/{ns}/jobs/{name}", {"propagationPolicy": "Background"})
    except KubeError as exc:
        if " 404 " not in str(exc):
            raise


def job_pods(ns: str, name: str) -> list[dict[str, Any]]:
    q = urllib.parse.urlencode({"labelSelector": f"job-name={name}"})
    return _api("GET", f"/api/v1/namespaces/{ns}/pods?{q}").get("items", [])


# ---- the Job for one run ------------------------------------------------------------------------

def template() -> dict[str, Any]:
    path = Path(config.env("ELTMO_K8S_JOB_TEMPLATE") or "/etc/eltmo/job-template.json")
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise KubeError(f"Could not read the Job template {path}: {exc}") from exc


def job_for(run_id: int, pool: str, tpl: dict[str, Any]) -> dict[str, Any]:
    """The Job that runs one claimed run, from the template: the first container runs it."""
    job = copy.deepcopy(tpl)
    job.setdefault("apiVersion", "batch/v1")
    job.setdefault("kind", "Job")
    meta = job.setdefault("metadata", {})
    meta.pop("generateName", None)
    meta["name"] = f"eltmo-run-{run_id}-{secrets.token_hex(3)}"
    labels = {"app.kubernetes.io/component": "run", "eltmo.dev/run-id": str(run_id),
              "eltmo.dev/pool": _label(pool)}
    meta["labels"] = {**(meta.get("labels") or {}), **labels}
    spec = job.setdefault("spec", {})
    spec["backoffLimit"] = 0  # a run is never retried by Kubernetes; jobs have their own retries
    spec.setdefault("ttlSecondsAfterFinished", 3600)
    pod = spec.setdefault("template", {})
    pod_meta = pod.setdefault("metadata", {})
    pod_meta["labels"] = {**(pod_meta.get("labels") or {}), **labels}
    pod_spec = pod.setdefault("spec", {})
    pod_spec["restartPolicy"] = "Never"
    containers = pod_spec.get("containers") or []
    if not containers:
        raise KubeError("The Job template has no containers")
    c = containers[0]
    c["command"] = ["python", "-m", "app.worker"]
    c["args"] = ["--run-one", str(run_id)]
    c["env"] = [e for e in (c.get("env") or []) if e.get("name") not in config.names("ELTMO_RUNNER_EXECUTOR")]
    c["env"] += [{"name": n, "value": "local"} for n in config.names("ELTMO_RUNNER_EXECUTOR")]  # an older image reads an older name
    return job


def _label(value: str) -> str:
    out = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in value)[:63].strip("-_.")
    return out or "default"


def _job_state(job: dict[str, Any] | None) -> str:
    if job is None:
        return "gone"
    status = job.get("status") or {}
    for cond in status.get("conditions") or []:
        if cond.get("status") == "True" and cond.get("type") in ("Complete", "SuccessCriteriaMet"):
            return "succeeded"
        if cond.get("status") == "True" and cond.get("type") in ("Failed", "FailureTarget"):
            return "failed"
    if status.get("succeeded"):
        return "succeeded"
    if status.get("failed"):
        return "failed"
    return "running"


def why_pod_ended(ns: str, name: str) -> str:
    """A short reason from the Job's pod: OOMKilled, Evicted, an image pull error, an exit code."""
    try:
        pods = job_pods(ns, name)
    except KubeError as exc:
        return str(exc)
    for pod in pods:
        status = pod.get("status") or {}
        if status.get("reason"):  # Evicted, DeadlineExceeded...
            return f"{status['reason']}: {status.get('message') or ''}".strip(": ")
        for cs in status.get("containerStatuses") or []:
            state = cs.get("state") or {}
            if "terminated" in state:
                t = state["terminated"]
                return f"{t.get('reason') or 'Terminated'} (exit code {t.get('exitCode')})"
            if "waiting" in state:
                w = state["waiting"]
                return f"{w.get('reason')}: {w.get('message') or ''}".strip(": ")
    return "the pod ended without finishing the run"


def _fail(run_id: int, msg: str, status: str = "error") -> None:
    run = store.get_run(run_id)
    if run and run["status"] in ("running", "queued"):
        store.append_log(run_id, msg)
        store.finish_run(run_id, status, None, None)
    store.update_queue(run_id, status="done")


async def run_in_pod(entry: dict[str, Any], key: str | None) -> None:
    """Start the run's Job and follow it until the run ends. Holds the project folder meanwhile."""
    run_id = entry["run_id"]
    ns = namespace()
    if key:
        while key in _keys:  # another pod is using this checkout
            await asyncio.sleep(1)
        _keys[key] = run_id
    name = None
    try:
        body = job_for(run_id, entry.get("pool") or "default", template())
        name = body["metadata"]["name"]
        await asyncio.to_thread(create_job, ns, body)
        store.append_log(run_id, f"Started in Kubernetes Job {ns}/{name}.\n")
        cancel_at: float | None = None
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(POLL)
            q = store.queue_entry(run_id) or {}
            if q.get("cancel_requested") and cancel_at is None:
                cancel_at = loop.time()
            if cancel_at is not None and loop.time() - cancel_at > CANCEL_GRACE:
                await asyncio.to_thread(delete_job, ns, name)
                _fail(run_id, f"\nCancelled: Job {name} deleted.\n", status="cancelled")
                return
            state = _job_state(await asyncio.to_thread(get_job, ns, name))
            if state == "running":
                continue
            run = store.get_run(run_id)
            if run and run["status"] in ("running", "queued"):
                reason = await asyncio.to_thread(why_pod_ended, ns, name)
                _fail(run_id, f"\nThe run's pod {name} ended before the run finished: {reason}\n")
            else:
                store.update_queue(run_id, status="done")
            return
    except Exception as exc:  # noqa: BLE001
        log.exception("run %s: Kubernetes Job failed", run_id)
        if name:
            try:
                await asyncio.to_thread(delete_job, ns, name)
            except Exception:  # noqa: BLE001
                pass
        _fail(run_id, f"\nCould not run this in its own pod: {exc}\n")
    finally:
        if key and _keys.get(key) == run_id:
            _keys.pop(key, None)
