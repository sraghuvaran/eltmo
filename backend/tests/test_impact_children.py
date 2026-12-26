from __future__ import annotations

from app import impact


def _m(sql: str) -> dict:
    model = {"name": "orders", "resource_type": "model", "package_name": "shop", "raw_code": sql,
             "checksum": {"checksum": sql}, "config": {"materialized": "table"}, "depends_on": {"nodes": []}}
    return {"metadata": {"project_name": "shop"}, "nodes": {"model.shop.orders": model},
            # the child map names a unit test and a saved query, which have no entry under "nodes"
            "child_map": {"model.shop.orders": ["unit_test.shop.orders.test_orders", "saved_query.shop.weekly"]}}


def test_children_without_a_node_still_have_a_type_and_name():
    out = impact.analyze(_m("select 1"), _m("select 2"))
    assert [m["unique_id"] for m in out["modified"]] == ["model.shop.orders"]
    got = {d["unique_id"]: d for d in out["downstream"]}
    assert got["saved_query.shop.weekly"]["resource_type"] == "saved_query" and got["saved_query.shop.weekly"]["name"] == "weekly"
    assert "unit_test.shop.orders.test_orders" not in got and out["counts"]["tests"] == 1
