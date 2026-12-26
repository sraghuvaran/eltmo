"""How the models of a data product connect, and the drafted setup, checked with dbt and MetricFlow themselves."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess

import pytest
from test_contracts import MANIFEST, _put_manifest, shop  # noqa: F401
from test_semantic_sql import YAML

from app import artifacts, explore, productjoins, products, store

O, C, R = "model.shop.orders", "model.shop.customers", "model.shop.report"


def _m(**nodes):
    m = copy.deepcopy(MANIFEST)
    m["nodes"].update(nodes)
    return m


def _rel(at, column, to, field, **kw):
    return {"resource_type": "test", "name": f"rel_{column}", "attached_node": at, "column_name": column, "depends_on": {"nodes": [to, at]},
            "test_metadata": {"name": "relationships", "kwargs": {"column_name": column, "to": f"ref('{to.split('.')[-1]}')", "field": field}}, "config": {}, **kw}


def _sm(name, entities, **kw):
    return {"name": name, "original_file_path": "models/schema.yml", "depends_on": {"nodes": [f"model.shop.{name}"]}, "entities": entities, **kw}


def _links(m, ids=(O, C)):
    got = productjoins.of({"id": 1, "path": "/nowhere"}, m, list(ids))
    return [(x["from_name"], x["from_column"], x["to_name"], x["to_column"], x["sources"], x["usable"]) for x in got["links"]], got


def test_one_connection_is_shown_once_with_everything_that_says_so():
    m = _m(**{"test.shop.rel": _rel(O, "customer_id", C, "id")})
    m["nodes"][O]["columns"]["customer_id"]["constraints"] = [{"type": "foreign_key", "to": "ref('customers')", "to_columns": ["id"]}]
    assert _links(m)[0] == [("orders", "customer_id", "customers", "id", ["test", "foreign key"], False)]
    m["semantic_models"] = {"a": _sm("orders", [{"name": "customer", "type": "foreign", "expr": "customer_id"}]),
                            "b": _sm("customers", [{"name": "customer", "type": "primary", "expr": "id"}])}
    assert _links(m)[0] == [("orders", "customer_id", "customers", "id", ["test", "foreign key", "semantic model"], True)]
    # the far side has to be a key: two foreign entities do not join
    m["semantic_models"]["b"]["entities"][0]["type"] = "foreign"
    assert _links(m)[0][0][5] is False


@pytest.mark.parametrize("said", [
    {"type": "foreign_key", "columns": ["customer_id"], "expression": "main.customers (id)"},
    {"type": "foreign_key", "columns": ["customer_id"], "to": '"dev"."main"."customers"', "to_columns": ["id"]},
])
def test_a_foreign_key_is_read_however_it_is_written(said):
    m = _m()
    m["nodes"][O]["constraints"] = [said]
    assert _links(m)[0] == [("orders", "customer_id", "customers", "id", ["foreign key"], False)]


def test_models_without_a_connection_are_named_with_a_guess_and_what_is_outside():
    m = _m(**{"test.shop.rel": _rel(O, "customer_id", C, "id")})
    links, got = _links(m, (O, R))
    assert links == [] and [(a["name"], a["outside"]) for a in got["alone"]] == [("orders", ["customers"]), ("report", [])]
    links, got = _links(_m())
    assert links == [] and [(g["from_name"], g["from_column"], g["to_name"], g["to_column"]) for g in got["guesses"]] == [("orders", "customer_id", "customers", "id")]
    assert _links(m, (O,))[1]["alone"] == []  # one model has nothing to connect to
    assert got["keys"][O] == ["id"]
    assert _links(_m(**{"test.shop.rel": _rel(O, "customer_id", C, "id")}))[1]["guesses"] == []  # tied already


def test_a_draft_needs_a_calendar_and_an_edit_role(shop):  # noqa: F811
    c, pid, folder = shop
    c.post(f"/api/projects/{pid}/products", json={"name": "sales", "models": ["orders", "customers"], "audience": "Everyone", "questions": ["What sold?", ""],
                                                  "limits": "No refunds", "links": [{"title": " ", "url": "https://example.com"}]})
    got = c.get(f"/api/projects/{pid}/products/sales").json()
    assert got["audience"] == "Everyone" and got["questions"] == ["What sold?"] and got["limits"] == "No refunds"
    assert got["members"][0]["description"] == "One row per order" and got["members"][0]["health"]["status"]
    guess = got["connections"]["guesses"][0]
    body = {k: guess[k] for k in ("from", "from_column", "to", "to_column")}
    res = c.post(f"/api/projects/{pid}/products/sales/connection/draft", json=body)
    assert res.status_code == 400 and "calendar" in res.json()["detail"]
    m = _m(**{"model.shop.spine": {"resource_type": "model", "package_name": "shop", "name": "metricflow_time_spine"}})
    _put_manifest(folder, m)
    before = (folder / "models/schema.yml").read_text()
    made = c.post(f"/api/projects/{pid}/products/sales/connection/draft", json=body).json()
    assert "guess" in made["notes"][0] and made["entity"] == "customer" and (folder / "models/schema.yml").read_text() == before
    assert c.post(f"/api/projects/{pid}/products/sales/connection/draft", json={**body, "to_column": "x"}).status_code == 400
    # a file that changed after the person looked is not overwritten
    (folder / "models/schema.yml").write_text(before + "# more\n")
    assert c.post(f"/api/projects/{pid}/products/sales/connection", json={**body, "mark": made["mark"]}).status_code == 400
    bad = c.post(f"/api/projects/{pid}/products", json={"name": "x", "models": ["orders"], "links": [{"title": "x", "url": "javascript:alert(1)"}]})
    assert bad.status_code == 400


# ---- with dbt -------------------------------------------------------------------------------------------------------

@pytest.fixture()
def real(tmp_path, monkeypatch):
    """Orders with metrics, and customers and items that only a test ties to them."""
    if not shutil.which("dbt"):
        pytest.skip("dbt is not installed")
    monkeypatch.setenv("ELTMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("ELTMO_DATABASE_URL", raising=False)
    store.init()
    root = tmp_path / "shop"
    (root / "models").mkdir(parents=True)
    (root / "products").mkdir()
    (root / "dbt_project.yml").write_text("name: shop\nversion: '1.0'\nprofile: shop\nmodels: {+materialized: table}\n")
    (root / "profiles.yml").write_text(f"shop:\n  target: dev\n  outputs:\n    dev: {{type: duckdb, path: {root}/w.duckdb}}\n")
    (root / "models/orders.sql").write_text("select i as order_id, i % 7 as customer_id, date '2026-01-01' + (i % 90)::int as order_date, 'x' as status, i as amount from range(200) t(i)")
    (root / "models/customers.sql").write_text("select i as customer_id, case when i < 3 then 'north' else 'south' end as region, date '2025-01-01' as signed_up, 'a' as status from range(7) t(i)")
    (root / "models/items.sql").write_text("select i as item_id, i % 200 as order_id, 'p' as product from range(400) t(i)")
    (root / "models/spine.sql").write_text("select unnest(generate_series(date '2025-01-01', date '2026-12-31', interval 1 day))::date as date_day")
    head, tail = YAML.lstrip().split("- name: customers\n", 1)
    head = head.replace("  - {name: customer, type: foreign, expr: customer_id}\n", "")
    (root / "models/schema.yml").write_text(head + tail[tail.index("metrics:"):] + """- name: orders
  columns:
  - name: customer_id
    data_tests: [{relationships: {arguments: {to: ref('customers'), field: customer_id}}}]
- name: customers
  columns:
  - name: customer_id
    data_tests: [unique]
""")
    (root / "models/items.yml").write_text("""models:
  - name: items  # each line of an order
    columns:
      - name: item_id
        data_tests: [unique]
      - name: order_id
        data_tests: [{relationships: {arguments: {to: ref('orders'), field: order_id}}}]
""")
    (root / "products/sales.yml").write_text(json.dumps({"kind": "DataProduct", "name": "sales", "models": ["orders", "customers", "items"]}))

    def build():
        for command in ("build", "docs generate"):
            done = subprocess.run(["dbt", *command.split(), "--profiles-dir", str(root)], cwd=root, capture_output=True, text=True)
            assert done.returncode == 0, done.stdout[-2500:]

    build()
    return {"id": 1, "path": str(root), "db": str(root / "w.duckdb")}, root, build


def test_a_saved_draft_builds_and_metrics_can_use_it(real):
    project, root, build = real

    def now():
        m = artifacts.manifest(project)
        return productjoins.of(project, m, products.resolve(m, ["orders", "customers", "items"])[0])

    first = {(x["from_name"], x["to_name"]): x for x in now()["links"]}
    assert set(first) == {("orders", "customers"), ("items", "orders")} and not any(x["usable"] for x in first.values())
    for x in first.values():
        made = productjoins.draft(project, "sales", x)
        assert x["can_draft"]
        old = {f["path"]: (root / f["path"]).read_text() for f in made["files"]}
        for f in made["files"]:  # only lines are added
            lines = iter(f["after"].splitlines())
            assert all(line in lines for line in f["before"].splitlines()), f["after"]
            assert old[f["path"]] == f["before"]
        with pytest.raises(productjoins.JoinError, match="changed since"):
            productjoins.save(project, "sales", x, "other")
        productjoins.save(project, "sales", x, made["mark"])
    assert all(x["saved"] and not x["usable"] and not x["can_draft"] for x in now()["links"])  # it counts after a build
    with pytest.raises(productjoins.JoinError, match="set up already"):
        productjoins.draft(project, "sales", next(iter(first.values())))
    build()
    assert all(x["usable"] for x in now()["links"])
    layer = explore._layer(project)
    fields = {d.lower() for d in layer.metrics["revenue"]["dimensions"]}
    assert {"customer__region", "customer__signed_up"} <= fields
