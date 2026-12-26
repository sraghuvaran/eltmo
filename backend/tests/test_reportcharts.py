"""The report builder: a page is read into blocks, and a change rewrites only the block it is about."""
import shutil
import subprocess

import pytest

from app import reportcharts as rc

PAGE = '''---
title: "Sales"
# kept
theme: {light: {}}
---

# Sales

Revenue is {% value metric="revenue" /%} so far.

{% filter_bar %}
    {% dropdown id="status" data="dbt.orders" value_column="status" multiple=true /%}
{% /filter_bar %}

```sql top
select * from dbt.orders
```

{% row %}
    {% big_value metric="revenue" /%}
    {% bar_chart data="dbt.orders" x="order_date" y="sum(amount)" date_grain="month" where="amount > 1" /%}
{% /row %}

{% table data="top" title="Two \\"words\\"" %}
    {% dimension value="status" /%}
    {% measure value="sum(amount)" fmt="usd" /%}
{% /table %}

{% tabs %}
    {% tab title="A" %}
    Some text.
    {% /tab %}
    {% tab title="B" %}
    {% /tab %}
{% /tabs %}

{% line_chart data=$source /%}
'''


def names(found):
    return [(b.get("tag") or b["kind"], names(b["children"])) if "children" in b else b.get("tag") or b["kind"] for b in found]


def test_a_page_as_blocks():
    found = rc.outline(PAGE)
    assert names(found) == ["text", ("filter_bar", ["dropdown"]), "sql", ("row", ["big_value", "bar_chart"]), "table",
                            ("tabs", [("tab", ["text"]), ("tab", [])]), "line_chart"]
    assert "{% value" in found[0]["text"]  # a value in a sentence belongs to the sentence
    assert found[2]["name"] == "top" and found[2]["text"] == "select * from dbt.orders"
    table = found[4]
    assert table["attrs"] == {"data": "top", "title": 'Two "words"'}
    assert table["parts"] == [{"tag": "dimension", "attrs": {"value": "status"}},
                              {"tag": "measure", "attrs": {"value": "sum(amount)", "fmt": "usd"}}]
    assert found[6]["attrs"] == {"data": {"$raw": "$source"}}
    for b in rc.flat(found):
        assert PAGE[b["start"]:b["end"]] == b["text"] or b["kind"] == "sql"
    assert "start" not in rc.public(found)[3]["children"][0]
    assert rc.metric_names(PAGE) == {"revenue"}


def test_code_and_comments_are_not_blocks():
    text = '```\n{% bar_chart /%}\n```\n\n<!-- {% bar_chart /%} -->\n\n{% bar_chart metric="a" /%} {% bar_chart metric="b" /%}\n'
    assert names(rc.outline(text)) == ["text", "text", "bar_chart", "bar_chart"]


@pytest.mark.parametrize("attrs", [
    {"title": 'He said "hi" \\ there', "n": -1.5, "on": True, "off": False, "none": None},
    {"chart_options": {"series_colors": {">$7k": "#22c55e", "plain": "#fff"}, "zoom": True}, "x_sort": ["b", "a"]},
    {"comparison": {"compare_vs": {"$raw": "{{comp}}"}}, "tooltip_fields": [{"value": "sum(x)", "label": "X"}]},
    {"where": "a = 'it''s' and b like '%{{search}}%'"},
])
def test_settings_there_and_back(attrs):
    text = rc.render({"tag": "line_chart", "attrs": {"metric": "revenue", **attrs}})
    found = rc.outline(text)
    assert len(found) == 1 and found[0]["attrs"] == {"metric": "revenue", **attrs}
    assert rc.render(found[0]) == text


def test_long_blocks_take_one_line_per_setting():
    text = rc.render({"tag": "bar_chart", "attrs": {"data": "dbt.orders", "x": "a" * 60, "y": "b" * 60}})
    assert text.split("\n")[0] == "{% bar_chart" and rc.outline(text)[0]["attrs"]["x"] == "a" * 60


def do(text, **op):
    return rc.change(text, op)


def test_only_the_changed_block_changes():
    new = do(PAGE, action="replace", path=[3, 1], block={"tag": "pie_chart", "attrs": {"metric": "revenue", "category": "order__status"}})
    before, after = PAGE.split("\n"), new.split("\n")
    assert [a for a, b in zip(before, after) if a != b] == [next(a for a in before if "bar_chart" in a)]
    assert next(a for a in after if "pie_chart" in a) == '    {% pie_chart metric="revenue" category="order__status" /%}'

    tabs = do(PAGE, action="replace", path=[5], block={"tag": "tabs", "attrs": {"full_width": True}})
    assert tabs == PAGE.replace("{% tabs %}", "{% tabs full_width=true %}")


def test_add_move_and_remove():
    chart = {"tag": "big_value", "attrs": {"metric": "orders"}}
    line = '{% big_value metric="orders" /%}'
    assert do(PAGE, action="add", block=chart).endswith(f"{{% line_chart data=$source /%}}\n\n{line}\n")
    first = do(PAGE, action="add", at=0, block=chart)
    assert names(rc.outline(first))[:2] == ["big_value", "text"]
    inside = do(PAGE, action="add", parent=[5, 1], block=chart)
    assert names(rc.outline(inside))[5] == ("tabs", [("tab", ["text"]), ("tab", ["big_value"])])
    assert do("---\ntitle: x\n---\n", action="add", block=chart) == f"---\ntitle: x\n---\n\n{line}\n"

    for path, parent, at, want in (
        ([4], [], 0, ["table", "text"]), ([0], [], 2, [("filter_bar", ["dropdown"]), "text"]),
        ([4], [3], 1, ["text", ("filter_bar", ["dropdown"]), "sql", ("row", ["big_value", "table", "bar_chart"])]),
        ([3, 0], [], 0, ["big_value", "text", ("filter_bar", ["dropdown"]), "sql", ("row", ["bar_chart"])]),
        ([3, 0], [5, 0], None, ["text", ("filter_bar", ["dropdown"]), "sql", ("row", ["bar_chart"]), "table",
                                ("tabs", [("tab", ["text", "big_value"]), ("tab", [])])])):
        moved = do(PAGE, action="move", path=path, parent=parent, at=at)
        assert names(rc.outline(moved))[:len(want)] == want
        assert sorted("".join(moved.split())) == sorted("".join(PAGE.split()))  # nothing lost, nothing added

    assert names(rc.outline(do(PAGE, action="remove", path=[3])))[3] == "table"
    kept = do(PAGE, action="remove", path=[3], keep=True)
    assert names(rc.outline(kept))[3:6] == ["big_value", "bar_chart", "table"]
    side = do(PAGE, action="beside", path=[4])
    assert names(rc.outline(side))[3] == ("row", ["big_value", "bar_chart", "table"])
    text = "{% big_value metric=\"a\" /%}\n\n{% big_value metric=\"b\" /%}\n"
    assert names(rc.outline(do(text, action="beside", path=[1]))) == [("row", ["big_value", "big_value"])]


def test_what_cannot_be_done_says_why():
    chart = {"tag": "big_value", "attrs": {"metric": "x"}}
    for op, message in (
        (dict(action="move", path=[5], parent=[5, 0]), "into itself"),
        (dict(action="move", path=[4], parent=[5]), "can only hold tab"),
        (dict(action="move", path=[5, 0], parent=[]), "belongs inside tabs"),
        (dict(action="add", parent=[1], block=chart), "can only hold"),
        (dict(action="add", parent=[4], block=chart), "row, tab or section"),
        (dict(action="add", block={"tag": "bar_chart", "attrs": {}}), "Pick what to show"),
        (dict(action="add", block={"tag": "nope", "attrs": {}}), "nothing called nope"),
        (dict(action="add", block={"tag": "big_value", "attrs": {"metric": "x %} {% html"}}), "cannot contain"),
        (dict(action="add", block={"tag": "big_value", "attrs": {"metric": "x", "a /%}": 1}}), "cannot be written"),
        (dict(action="add", block={"tag": "big_value", "attrs": {"metric": {"$raw": "1 /%}"}}}), "not a variable"),
        (dict(action="add", block={"tag": "toggle", "attrs": {"id": "status"}}), "already something called status"),
        (dict(action="add", block={"tag": "toggle", "attrs": {"id": "a b"}}), "letters, numbers"),
        (dict(action="remove", path=[99]), "not there"), (dict(action="remove", path=[]), "not there"),
        (dict(action="beside", path=[0]), "nothing above"), (dict(action="x", path=[0]), "Unknown"),
    ):
        with pytest.raises(rc.ChartError, match=message):
            do(PAGE, **op)


def test_filters_and_who_follows_them():
    drop = {"tag": "dropdown", "attrs": {"id": "region", "data": "dbt.orders", "value_column": "region"}}
    text = do(PAGE, action="add", parent=[1], block=drop, follow={"as": "filters", "paths": [[3, 1], [4]]})
    chart = rc.outline(text)[3]["children"][1]
    assert chart["attrs"]["filters"] == ["region"] and rc.outline(text)[4]["attrs"]["filters"] == ["region"]
    assert "filters" not in rc.outline(text)[3]["children"][0]["attrs"]
    assert rc.outline(text)[4]["parts"] == rc.outline(PAGE)[4]["parts"]

    renamed = do(text, action="replace", path=[1, 1], block={**drop, "attrs": {**drop["attrs"], "id": "place"}},
                 follow={"as": "filters", "paths": [[4]]})
    assert rc.outline(renamed)[4]["attrs"]["filters"] == ["place"] and "region\"]" not in renamed
    assert "filters" not in rc.outline(renamed)[3]["children"][1]["attrs"]

    find = {"tag": "text_input", "attrs": {"id": "find"}}
    how = {"as": "where", "where": "status ilike '%{{find}}%'", "paths": [[3, 1]]}
    text = do(PAGE, action="add", parent=[1], block=find, follow=how)
    assert rc.outline(text)[3]["children"][1]["attrs"]["where"] == "amount > 1 and status ilike '%{{find}}%'"
    gone = do(text, action="remove", path=[1, 1])
    assert rc.outline(gone)[3]["children"][1]["attrs"]["where"] == "amount > 1" and "find" not in gone

    grain = do(PAGE, action="add", block={"tag": "date_grain_selector", "attrs": {"id": "per"}}, follow={"as": "date_grain", "paths": [[3, 1]]})
    assert "date_grain={{per}}" in grain
    with pytest.raises(rc.ChartError):
        do(PAGE, action="add", block=find, follow={**how, "where": "status = 1"})


def test_where_is_split_only_at_its_own_ands():
    assert rc._fragments("a = 'x and y' and (b = 1 and c = 2) and d between 1 and 2 AND e in (1, 2)") == [
        "a = 'x and y'", "(b = 1 and c = 2)", "d between 1 and 2", "e in (1, 2)"]


def test_page_settings_keep_the_other_lines():
    text = do(PAGE, action="settings", settings={"title": "New: one", "cross_filter": True})
    assert text.startswith('---\ntitle: "New: one"\n# kept\ntheme: {light: {}}\ncross_filter: true\n---\n\n# Sales')
    assert rc.settings(text)["cross_filter"] is True
    assert "cross_filter" not in do(text, action="settings", settings={"cross_filter": None})
    assert do("# Hi\n", action="settings", settings={"title": "T"}) == '---\ntitle: "T"\n---\n\n# Hi\n'
    for bad in ({"title": ""}, {"page_width": "wide"}, {"cross_filter": "yes"}, {"theme": 1}):
        with pytest.raises(rc.ChartError):
            do(PAGE, action="settings", settings=bad)


def test_preview_brings_the_queries_and_filters_a_block_uses():
    page = rc.alone(PAGE, '{% table data="top" filters=["status"] /%}')
    assert "select * from dbt.orders" in page and 'id="status"' in page and "bar_chart" not in page
    assert "top" not in rc.alone(PAGE, '{% big_value metric="revenue" /%}')


def test_tabs_start_with_tabs():
    text = do("", action="add", block={"tag": "tabs", "attrs": {}, "names": ["One", "Two"]})
    assert names(rc.outline(text)) == [("tabs", [("tab", []), ("tab", [])])] and 'title="Two"' in text


@pytest.mark.skipif(not shutil.which("evidence"), reason="the Evidence program is not installed")
def test_evidence_accepts_every_kind_of_block(tmp_path):
    """One of each, filled in with whatever its settings ask for: Evidence's own check finds no mistake in the writing."""
    fill = {"table": "dbt.orders", "column": "status", "sql": "sum(amount)", "metric": "revenue", "format": "usd"}
    texts = []
    for tag, t in rc.catalog()["tags"].items():
        if t.get("hidden") or t.get("parents") or t.get("body") or tag in ("partial", "repeat", "else", "else_if", "commentary", "table", "image", "progress_bars"):
            continue
        attrs = {}
        for a in t["attributes"]:
            if a.get("required") or a.get("suggested"):
                attrs[a["name"]] = (f"f_{tag}" if a["name"] == "id" else "status" if a["name"] in ("x", "source", "target", "column", "dimension") and a.get("use") == "sql"
                                    else fill.get(a.get("use")) or {"number": 1, "bool": True, "list": [1, 2]}.get(a["kind"], "x"))
        parts = [{"tag": "bar", "attrs": {"y": "sum(amount)"}}] if tag == "combo_chart" else []
        texts.append(rc.render({"tag": tag, "attrs": attrs, "parts": parts}))
    assert len(texts) > 50
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages/home.md").write_text("# All\n\n" + "\n\n".join(texts) + "\n")
    from app import reports
    import yaml
    (tmp_path / "connection.yaml").write_text(yaml.safe_dump(reports._CONNECTIONS["duckdb"]))
    done = subprocess.run(["evidence", "validate"], cwd=tmp_path, capture_output=True, text=True, timeout=60,
                          env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "EVIDENCE_TELEMETRY_DISABLED": "true"}, executable=shutil.which("evidence"))
    print(done.stdout, done.stderr)
    assert done.returncode == 0


def test_a_new_filter_goes_into_the_bar_at_the_top():
    page = "---\ntitle: Sales\n---\n\n# Sales\n\n" + '{% big_value metric="revenue" /%}\n'
    drop = {"tag": "dropdown", "attrs": {"id": "status", "data": "dbt.orders", "value_column": "status"}}
    once = rc.change(page, {"action": "add", "parent": [], "place": "top", "block": drop, "follow": {"as": "filters", "paths": [[1]]}})
    kinds = [b.get("tag") or b["kind"] for b in rc.outline(once)]
    assert kinds == ["text", "filter_bar", "big_value"]
    assert 'filters=["status"]' in once
    twice = rc.change(once, {"action": "add", "parent": [], "place": "top", "block": {"tag": "text_input", "attrs": {"id": "name"}}})
    assert [c["tag"] for c in rc.outline(twice)[1]["children"]] == ["dropdown", "text_input"]
    tabs = rc.change(twice, {"action": "add", "parent": [], "place": "top", "block": {"tag": "input_tabs", "attrs": {**drop["attrs"], "id": "tab"}}})
    assert [b.get("tag") or b["kind"] for b in rc.outline(tabs)] == ["text", "filter_bar", "input_tabs", "big_value"]
