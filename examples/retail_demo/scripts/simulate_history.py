"""Create a realistic run history for the demo through the Eltmo API.

Registers this project (if needed) and runs a sequence of dbt commands, including
one run with simulated bad upstream data, so the Runs and Observability pages
have successes, failures and recoveries to show.

Usage: python scripts/simulate_history.py [--url http://localhost:8000] [--target dev]
Uses only the standard library.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]

STEPS = [
    ("seed", "", ""),
    ("build", "", ""),
    ("source freshness", "", ""),
    ("build", "tag:daily", ""),
    ("build", "", "{demo_inject_issues: true}"),   # bad upstream data: duplicate and negative payments
    ("test", "tag:finance", ""),
    ("build", "", ""),                              # fixed: everything green again
    ("build", "tag:weekly", ""),
]


def call(base: str, method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as res:
        return json.loads(res.read() or b"null")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000")
    ap.add_argument("--target", default=None)
    args = ap.parse_args()

    projects = call(args.url, "GET", "/api/projects")
    project = next((p for p in projects if Path(p["path"]) == PROJECT_DIR), None)
    if not project:
        project = call(args.url, "POST", "/api/projects",
                       {"path": str(PROJECT_DIR), "name": "Retail demo", "target": args.target})
        print(f"Registered project {project['id']}")
    pid = project["id"]

    for command, select, vars_ in STEPS:
        run = call(args.url, "POST", f"/api/projects/{pid}/runs",
                   {"command": command, "select": select, "vars": vars_, "refresh_catalog": command == "build"})
        while True:
            time.sleep(1)
            detail = call(args.url, "GET", f"/api/runs/{run['id']}")
            if detail["status"] != "running":
                break
        label = f"{command} {select} {vars_}".strip()
        print(f"run {run['id']:>3}  {detail['status']:<8} {label}")
    print(f"\nOpen {args.url}/p/{pid}/overview")


if __name__ == "__main__":
    main()
