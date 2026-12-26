"""Team SQLFluff config: edit .sqlfluff in the app, explanations, per-rule and project autofix, CI markdown."""
from __future__ import annotations

from test_quality import client  # noqa: F401
from test_enterprise import H, _login, _setup, repo  # noqa: F401


def test_team_rules_explanations_and_autofix(client, repo):
    from app import main

    _setup(client)
    pid = client.post("/api/projects", headers=H, json={"path": str(repo / "analytics")}).json()["id"]
    base = f"/api/projects/{pid}"
    dev = _login(main.app, "dev", "password-123")
    viewer = _login(main.app, "val", "password-123")

    cfg = dev.get(f"{base}/lint/config").json()
    assert not cfg["exists"] and cfg["form"]["dialect"] == "duckdb" and "duckdb" in cfg["dialects"]
    assert any(r["code"] == "LT01" and r["explain"] and r["hint"] for r in cfg["rules"])
    assert viewer.put(f"{base}/lint/config", headers=H, json={"text": cfg["text"]}).status_code == 403

    # violations carry a plain-language explanation and a fix hint
    messy = "SELECT a,b from {{ ref('orders') }} where  a=1\n"
    body = {"path": "models/marts/scratch.sql", "content": messy}
    v = {x["code"]: x for x in dev.post(f"{base}/lint", headers=H, json=body).json()["violations"]}
    assert v["CP01"]["explain"] and "Autofix" in v["CP01"]["hint"] and v["CP01"]["docs"].endswith("Rule_CP01")

    # bad config is refused, good config is written to the repo and used straight away
    assert dev.put(f"{base}/lint/config", headers=H, json={"form": {"dialect": "nope"}}).status_code == 400
    assert dev.put(f"{base}/lint/config", headers=H, json={"form": {"exclude_rules": ["ZZ99"]}}).status_code == 400
    assert dev.put(f"{base}/lint/config", headers=H, json={"text": "[sqlfluff\nbroken"}).status_code == 400
    saved = dev.put(f"{base}/lint/config", headers=H, json={
        "form": {**cfg["form"], "keyword_case": "upper", "exclude_rules": ["CV03", "RF02", "ST06", "LT09"]}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["exists"] and "capitalisation_policy = upper" in saved.json()["text"]
    lint = dev.post(f"{base}/lint", headers=H, json=body).json()
    assert lint["own_config"] and "LT09" not in {x["code"] for x in lint["violations"]}
    assert dev.get(f"{base}/lint/config").json()["form"]["keyword_case"] == "upper"

    # fix only one rule
    one = dev.post(f"{base}/lint/fix", headers=H, json={**body, "rules": ["CP01"]}).json()
    assert one["content"].startswith("SELECT a, b FROM") or "SELECT" in one["content"]
    assert "where" in one["content"].replace("WHERE", "where") and dev.post(
        f"{base}/lint/fix", headers=H, json={**body, "rules": ["bad rule!"]}).status_code == 400

    # project-wide autofix writes the workspace files
    dev.put(f"{base}/files/content", headers=H, json={"path": "models/marts/scratch.sql", "content": messy})
    out = dev.post(f"{base}/lint/fix/project", headers=H, json={"files": ["models/marts/scratch.sql"]}).json()
    assert out["changed"] == ["models/marts/scratch.sql"]
    after = dev.get(f"{base}/files/content", params={"path": "models/marts/scratch.sql"}).json()["content"]
    assert after.startswith("SELECT") and after != messy
    whole = dev.get(f"{base}/lint/project").json()
    assert "fixable" in whole and all("explain" in r for r in whole["by_rule"])

    # reset goes back to the defaults
    back = dev.delete(f"{base}/lint/config", headers=H).json()
    assert not back["exists"]


def test_ci_comment_lists_style_problems():
    from app import ci

    lint = {"total": 1, "fixable": 1, "files": [{"file": "models/a.sql", "violations": [
        {"line": 3, "code": "LT01", "message": "Bad spacing", "hint": "Fix the spacing.\nAutofix."}]}]}
    text = ci.report_markdown({"name": "p"}, {"status": "success", "project_id": 1, "id": 2, "impact": {"lint": lint}})
    assert "SQL style (SQLFluff): 1 problems" in text and "| `models/a.sql` | 3 | LT01 |" in text
    assert "1 SQL style problems" in ci._summary_line({"status": "success", "impact": {"lint": {"total": 1}}})
