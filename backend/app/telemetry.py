"""Telemetry: metrics and structured logs, sent over OTLP to any OpenTelemetry collector.

Set OTEL_EXPORTER_OTLP_ENDPOINT (e.g. http://otel-collector:4318) to export metrics and logs over
OTLP/HTTP; the other standard OTEL_* variables (headers, service name, resource attributes, export
interval) work as usual. Without it, metrics are still counted in memory and an admin can read
them in Prometheus text format at /api/metrics.

ELTMO_LOG_FORMAT=json writes one JSON object per log line to stderr, for log shippers.

Metrics (the names start with ELTMO_METRICS_PREFIX, default "datakiln", so dashboards from before the
rename keep working; the files for new installs set it to "eltmo"):
  eltmo.http.requests             counter    method, route, status
  eltmo.http.duration             histogram  seconds; method, route, status
  eltmo.dbt.runs                  counter    command, status, source
  eltmo.dbt.run.duration          histogram  seconds; command, status, source
  eltmo.job.runs                  counter    job, environment, status
  eltmo.job.run.duration          histogram  seconds; job, environment, status
  eltmo.alerts                    counter    action
  eltmo.sla.breaches              counter    kind
  eltmo.queue.depth               gauge      queued runs per pool
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
from datetime import datetime, timezone
from typing import Any

from . import config

log = logging.getLogger("eltmo.telemetry")

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 600, 1800, 3600)
HISTOGRAMS = {"eltmo.http.duration", "eltmo.dbt.run.duration", "eltmo.job.run.duration"}
_lock = threading.Lock()
_counters: dict[tuple[str, tuple], float] = {}
_hists: dict[tuple[str, tuple], list[float]] = {}  # bucket counts..., sum, count
_otel: dict[str, Any] = {}


def _name(name: str) -> str:
    """The name a metric is published under."""
    return (config.env("ELTMO_METRICS_PREFIX") or "datakiln") + name.removeprefix("eltmo")


def _key(attrs: dict[str, Any] | None) -> tuple:
    return tuple(sorted((k, str(v)) for k, v in (attrs or {}).items()))


def count(name: str, value: float = 1, attrs: dict[str, Any] | None = None) -> None:
    with _lock:
        k = (name, _key(attrs))
        _counters[k] = _counters.get(k, 0) + value
    inst = _instrument(name, "counter")
    if inst is not None:
        inst.add(value, attrs or {})


def record(name: str, value: float, attrs: dict[str, Any] | None = None) -> None:
    with _lock:
        k = (name, _key(attrs))
        h = _hists.setdefault(k, [0.0] * (len(BUCKETS) + 2))
        for i, b in enumerate(BUCKETS):
            if value <= b:
                h[i] += 1
        h[-2] += value
        h[-1] += 1
    inst = _instrument(name, "histogram")
    if inst is not None:
        inst.record(value, attrs or {})


def _instrument(name: str, kind: str) -> Any:
    meter = _otel.get("meter")
    if meter is None:
        return None
    inst = _otel.get(name)
    if inst is None:
        if kind == "counter":
            inst = meter.create_counter(_name(name))
        else:
            inst = meter.create_histogram(_name(name), unit="s")
        _otel[name] = inst
    return inst


# ---- what the app reports -----------------------------------------------------------------------

def http_request(method: str, route: str, status: int, seconds: float) -> None:
    attrs = {"method": method, "route": route, "status": status}
    count("eltmo.http.requests", 1, attrs)
    record("eltmo.http.duration", seconds, attrs)


def run_finished(project: dict[str, Any], command: str, status: str, seconds: float, source: str | None) -> None:
    attrs = {"command": command, "status": status, "source": source or "ui", "project": project.get("name") or ""}
    count("eltmo.dbt.runs", 1, attrs)
    record("eltmo.dbt.run.duration", seconds, attrs)
    event("dbt run finished", run_command=command, run_status=status, duration_s=round(seconds, 3),
          project=project.get("name"), workspace=project.get("workspace"))


def job_finished(job: dict[str, Any], jr_id: int, status: str) -> None:
    from . import store

    row = store.get_job_run_row(jr_id) or {}
    env = store.get_environment(job["environment_id"]) if job.get("environment_id") else None
    attrs = {"job": job["name"], "environment": env["name"] if env else "main", "status": status}
    count("eltmo.job.runs", 1, attrs)
    if row.get("elapsed") is not None:
        record("eltmo.job.run.duration", float(row["elapsed"]), attrs)
    event("job run finished", job=job["name"], job_run_id=jr_id, job_status=status,
          environment=attrs["environment"], duration_s=row.get("elapsed"))


def event(message: str, **attrs: Any) -> None:
    """A structured log line (JSON on stderr with ELTMO_LOG_FORMAT=json, and OTLP when exporting)."""
    logging.getLogger("eltmo.events").info(message, extra={"attrs": {k: v for k, v in attrs.items() if v is not None}})


def _queue_depth() -> dict[str, int]:
    from . import store

    try:
        return {"default": 0, **store.queue_depth()}
    except Exception:  # noqa: BLE001
        return {}


# ---- Prometheus text, for /api/metrics -----------------------------------------------------------

def _prom_name(name: str) -> str:
    return _name(name).replace(".", "_")


def _labels(key: tuple, extra: tuple = ()) -> str:
    items = [*key, *extra]
    if not items:
        return ""
    esc = [(k, str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")) for k, v in items]
    return "{" + ",".join(f'{k}="{v}"' for k, v in esc) + "}"


def prometheus_text() -> str:
    lines: list[str] = []
    with _lock:
        counters = dict(_counters)
        hists = {k: list(v) for k, v in _hists.items()}
    seen: set[str] = set()
    for (name, key), value in sorted(counters.items()):
        pname = _prom_name(name) + "_total"
        if pname not in seen:
            lines.append(f"# TYPE {pname} counter")
            seen.add(pname)
        lines.append(f"{pname}{_labels(key)} {value:g}")
    for (name, key), h in sorted(hists.items()):
        pname = _prom_name(name) + "_seconds"
        if pname not in seen:
            lines.append(f"# TYPE {pname} histogram")
            seen.add(pname)
        for i, b in enumerate(BUCKETS):
            lines.append(f"{pname}_bucket{_labels(key, (('le', f'{b:g}'),))} {h[i]:g}")
        lines.append(f"{pname}_bucket{_labels(key, (('le', '+Inf'),))} {h[-1]:g}")
        lines.append(f"{pname}_sum{_labels(key)} {h[-2]:g}")
        lines.append(f"{pname}_count{_labels(key)} {h[-1]:g}")
    depth, age, healthy = (_prom_name(f"eltmo.{n}") for n in ("queue.depth", "backup.age.hours", "backup.healthy"))
    lines.append(f"# TYPE {depth} gauge")
    for pool, n in sorted(_queue_depth().items()):
        lines.append(f'{depth}{{pool="{pool}"}} {n}')
    try:
        from . import backup

        info = backup.status()
        lines.append(f"# TYPE {age} gauge")
        if info["age_hours"] is not None:
            lines.append(f"{age} {info['age_hours']:g}")
        lines.append(f"# TYPE {healthy} gauge")
        lines.append(f"{healthy} {1 if info['healthy'] else 0}")
    except Exception:  # noqa: BLE001 - metrics must never fail because of the backup check
        pass
    return "\n".join(lines) + "\n"


def reset() -> None:
    with _lock:
        _counters.clear()
        _hists.clear()


# ---- logging -------------------------------------------------------------------------------------

class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
               "level": record.levelname.lower(), "logger": record.name, "message": record.getMessage(),
               "instance": _instance()}
        out.update(getattr(record, "attrs", None) or {})
        if record.exc_info:
            out["exception"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def _instance() -> str:
    from . import runner

    return runner.instance_name()


class _OtlpHandler(logging.Handler):
    """Send Python log records to the OpenTelemetry logger provider."""

    def __init__(self, provider: Any) -> None:
        super().__init__()
        self._logger = provider.get_logger("eltmo")

    def emit(self, record: logging.LogRecord) -> None:
        try:
            try:
                from opentelemetry.logs import SeverityNumber  # type: ignore[import-not-found]  # noqa: PLC0415
            except ImportError:
                from opentelemetry._logs import SeverityNumber  # noqa: PLC0415

            sev = {"DEBUG": SeverityNumber.DEBUG, "INFO": SeverityNumber.INFO, "WARNING": SeverityNumber.WARN,
                   "ERROR": SeverityNumber.ERROR, "CRITICAL": SeverityNumber.FATAL}.get(record.levelname)
            attrs = {"logger": record.name, **{k: (v if isinstance(v, (str, int, float, bool)) else str(v))
                                               for k, v in (getattr(record, "attrs", None) or {}).items()}}
            self._logger.emit(timestamp=int(record.created * 1e9), severity_text=record.levelname,
                              severity_number=sev, body=record.getMessage(), attributes=attrs)
        except Exception:  # noqa: BLE001 - logging must never break the app
            pass


def _setup_logging() -> None:
    root = logging.getLogger()
    if (config.env("ELTMO_LOG_FORMAT") or "").lower() == "json":
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        for h in list(root.handlers):
            if getattr(h, "_eltmo", False):
                root.removeHandler(h)
        handler._eltmo = True  # type: ignore[attr-defined]
        root.addHandler(handler)
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            lg = logging.getLogger(name)
            lg.handlers = []
            lg.propagate = True
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)


def exporting() -> bool:
    return bool(os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_METRICS_ENDPOINT"))


def setup(reader: Any = None) -> bool:
    """Start exporting. ``reader`` (a metric reader) is for tests. Returns whether OTLP is on."""
    _setup_logging()
    if _otel.get("provider") or not (reader or exporting()):
        return bool(_otel.get("provider"))
    try:
        from opentelemetry import metrics  # noqa: PLC0415
        from opentelemetry.sdk.metrics import MeterProvider  # noqa: PLC0415
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader  # noqa: PLC0415
        from opentelemetry.sdk.resources import Resource  # noqa: PLC0415
    except ImportError:
        log.warning("OTEL_EXPORTER_OTLP_ENDPOINT is set but opentelemetry-sdk is not installed")
        return False
    resource = Resource.create({"service.name": os.environ.get("OTEL_SERVICE_NAME") or _name("eltmo"),
                                "service.instance.id": _instance()})
    if reader is None:
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter  # noqa: PLC0415

        reader = PeriodicExportingMetricReader(OTLPMetricExporter())
    provider = MeterProvider(resource=resource, metric_readers=[reader])
    meter = provider.get_meter("eltmo")

    def observe_queue(_options: Any) -> Any:
        from opentelemetry.metrics import Observation  # noqa: PLC0415

        return [Observation(n, {"pool": pool}) for pool, n in _queue_depth().items()]

    meter.create_observable_gauge(_name("eltmo.queue.depth"), callbacks=[observe_queue])
    _otel.update(provider=provider, meter=meter)
    if exporting():
        try:
            metrics.set_meter_provider(provider)
        except Exception:  # noqa: BLE001
            pass
        _setup_otlp_logs(resource)
    log.info("exporting metrics%s over OTLP", " and logs" if _otel.get("logs") else "")
    return True


def _setup_otlp_logs(resource: Any) -> None:
    if (config.env("ELTMO_OTEL_LOGS") or "on").lower() in ("off", "false", "0"):
        return
    try:
        from opentelemetry.sdk.logs import LoggerProvider  # noqa: PLC0415
        from opentelemetry.sdk.logs.export import BatchLogRecordProcessor  # noqa: PLC0415
        try:
            from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter  # noqa: PLC0415
        except ImportError:
            from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter  # noqa: PLC0415
    except ImportError:
        return
    provider = LoggerProvider(resource=resource)
    provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    handler = _OtlpHandler(provider)
    handler.setLevel(logging.INFO)
    logging.getLogger().addHandler(handler)
    _otel["logs"] = provider


def shutdown() -> None:
    for key in ("provider", "logs"):
        p = _otel.get(key)
        if p is not None:
            try:
                p.shutdown()
            except Exception:  # noqa: BLE001
                pass
    _otel.clear()

