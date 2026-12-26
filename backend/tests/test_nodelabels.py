"""Tags, group and access edited from the Catalog: written to YAML, read back with where each comes from."""
from __future__ import annotations

import copy
import json

import pytest
import yaml

from app import nodelabels
from test_governance import P, manifest, project  # noqa: F401 - project is a fixture

GROUPS = {f"group.shop.{g}": {"name": g, "package_name": "shop"} for g in ("sales", "finance")}


def _put(ctx, name, **body):
    c, pid, _ = ctx
    return c.put(f"/api/projects/{pid}/catalog/node/governance", params={"uid": P + name}, json=body)


def _labels(ctx, name):
    c, pid, _ = ctx
    res = c.get(f"/api/projects/{pid}/catalog/node/labels", params={"uid": P + name})
    assert res.status_code == 200, res.text
    return res.json()


def _entry(ctx, name):
    doc = yaml.safe_load((ctx[2] / "models" / "schema.yml").read_text())
    return next(m for m in doc["models"] if m["name"] == name)


@pytest.fixture()
def shop(project):  # noqa: F811
    folder = project[2]
    m = manifest(groups=copy.deepcopy(GROUPS))
    for uid, n in m["nodes"].items():
        n["fqn"] = ["shop", n["name"]]
    m["nodes"][P + "orders"]["tags"] = ["daily"]
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    (folder / "models" / "orders.sql").write_text("select 1 as order_id")
    return project


def test_tags_group_access_are_written_and_read_back(shop):
    assert _put(shop, "orders", tags=["daily", "#finance"], group="sales", access="public").status_code == 200
    assert _entry(shop, "orders")["config"] == {"tags": ["daily", "finance"], "group": "sales", "access": "public"}
    text = (shop[2] / "models" / "schema.yml").read_text()
    assert "# keep this comment" in text and "description: x" in text
    got = _labels(shop, "orders")
    assert got["tags"] == [{"name": "daily", "from": "yaml"}, {"name": "finance", "from": "yaml"}]
    assert (got["group"]["value"], got["access"]["value"]) == ("sales", "public")
    assert got["groups"] == ["finance", "sales"]
    # clearing everything leaves no empty config behind
    assert _put(shop, "orders", tags=[], group="", access="").status_code == 200
    assert "config" not in _entry(shop, "orders")


def test_top_level_keys_move_under_config(shop):
    """dbt refuses a group that is both at the top level and under config, and drops top-level tags there."""
    f = shop[2] / "models" / "schema.yml"
    f.write_text("models:\n  - name: orders\n    tags: [a, b]  # why\n    group: sales\n")
    assert _put(shop, "orders", tags=["b", "c"], group="finance").status_code == 200
    e = _entry(shop, "orders")
    assert e["config"] == {"tags": ["b", "c"], "group": "finance"} and "tags" not in e and "group" not in e


def test_what_is_set_elsewhere_is_shown_and_not_written(shop):
    folder = shop[2]
    (folder / "dbt_project.yml").write_text(
        "name: shop\nversion: '1.0'\nprofile: shop\nmodels:\n  +tags: all\n  shop:\n    +group: sales\n    orders:\n      +tags: [own]\n")
    (folder / "models" / "orders.sql").write_text(
        "{# config(tags='no') #}{{ config(materialized='table', tags=['nightly'], group='finance') }} select 1 as order_id")
    got = _labels(shop, "orders")
    assert {t["name"]: t["from"] for t in got["tags"]} == {"all": "project", "own": "project", "nightly": "sql"}
    assert got["group"] == {"value": "finance", "from": "sql", "fallback": "sales"}
    r = _put(shop, "orders", group="sales")
    assert r.status_code == 400 and "wins over the YAML" in r.json()["detail"]
    assert _put(shop, "orders", tags=["nightly", "mine"]).status_code == 200
    assert _entry(shop, "orders")["config"] == {"tags": ["mine"]}


@pytest.mark.parametrize("body,why", [
    ({"tags": ["two words"]}, "without spaces"),
    ({"tags": [""]}, "empty tag"),
    ({"group": "nope"}, "no group called nope"),
    ({"access": "secret"}, "private, protected or public"),
])
def test_bad_values_are_refused_and_nothing_is_written(shop, body, why):
    f = shop[2] / "models" / "schema.yml"
    before = f.read_text()
    r = _put(shop, "orders", **body)
    assert r.status_code == 400 and why in r.json()["detail"]
    assert f.read_text() == before


def test_private_models_stay_readable_by_their_group_only(shop):
    folder = shop[2]
    r = _put(shop, "old", group="sales", access="private")  # report reads old and has no group
    assert r.status_code == 400 and "read by report" in r.json()["detail"]
    m = json.loads((folder / "target" / "manifest.json").read_text())
    m["nodes"][P + "old"].update(access="private", group="sales")
    m["nodes"][P + "report"]["group"] = "sales"
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    r = _put(shop, "report", group="finance")  # it would lose the right to read old
    assert r.status_code == 400 and "private to the group sales" in r.json()["detail"]
    assert _put(shop, "report", group="sales").status_code == 200


def test_package_models_are_not_editable(shop):
    f = shop[2] / "target" / "manifest.json"
    m = json.loads(f.read_text())
    m["nodes"][P + "orders"]["package_name"] = "elementary"
    f.write_text(json.dumps(m))
    assert _labels(shop, "orders")["editable"] is False
    assert "dbt package" in _put(shop, "orders", tags=["x"]).json()["detail"]


def test_nothing_changed_leaves_the_file_alone(shop):
    f = shop[2] / "models" / "schema.yml"
    before = f.read_text()
    assert _put(shop, "orders", tags=[], group="").status_code == 200
    assert f.read_text() == before


def test_sql_config():
    assert nodelabels.sql_config("{{ config(tags='a', meta={'x': ')'}) }}")["tags"] == "a"
    assert nodelabels.sql_config("{{ config(tags=var('t')) }}")["tags"] is nodelabels.UNKNOWN
    assert nodelabels.sql_config("{{ config(schema='a' ~ 'b', tags=['a']) }}")["tags"] is nodelabels.UNKNOWN
    assert nodelabels.sql_config("{{ config(enabled=true, tags=['a']) }}")["tags"] == ["a"]
    assert nodelabels.sql_config("select 1") == {}
