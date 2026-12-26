"""Rich docs in the Catalog: description editor, doc blocks and images."""
from __future__ import annotations

import base64
import json

from tests.test_governance import P, manifest, project  # noqa: F401  (fixture)

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 20).decode()


def test_description_round_trip_keeps_doc_refs_and_comments(project):
    c, pid, folder = project
    uid = P + "orders"
    url = f"/api/projects/{pid}/catalog/node/description"
    raw = c.get(url, params={"uid": uid}).json()
    assert raw["description"] == "x" and raw["columns"] == {"order_id": "id"}
    text = "Orders.\n\n- **one** row per order\n- {{ doc('order_note') }}"
    res = c.put(url, params={"uid": uid}, json={"description": text, "columns": {"order_id": "The `id`"}})
    assert res.status_code == 200, res.text
    yml = (folder / "models" / "schema.yml").read_text()
    assert "# keep this comment" in yml and "{{ doc('order_note') }}" in yml and "description: |" in yml
    again = c.get(url, params={"uid": uid}).json()
    assert again["description"].strip() == text and again["columns"]["order_id"] == "The `id`"
    # clearing removes the keys
    c.put(url, params={"uid": uid}, json={"description": "", "columns": {"order_id": ""}})
    assert "description" not in (folder / "models" / "schema.yml").read_text()
    bad = c.put(url, params={"uid": uid}, json={"columns": {"nope": "x"}})
    assert bad.status_code == 400
    assert c.put(url, params={"uid": "test.shop.t1"}, json={"description": "x"}).status_code == 400


def test_assets_are_images_only_and_stay_in_asset_paths(project):
    c, pid, folder = project
    res = c.post(f"/api/projects/{pid}/catalog/assets", json={"name": "ER diagram.png", "data": PNG})
    assert res.status_code == 200, res.text
    assert res.json()["file"] == "assets/ER-diagram.png"
    got = c.get(f"/api/projects/{pid}/catalog/assets/assets/ER-diagram.png")
    assert got.status_code == 200 and got.headers["content-type"] == "image/png"
    assert c.get(f"/api/projects/{pid}/catalog/assets/ER-diagram.png").status_code == 200
    assert c.post(f"/api/projects/{pid}/catalog/assets", json={"name": "x.exe", "data": PNG}).status_code == 400
    (folder / "secret.png").write_bytes(b"x")
    assert c.get(f"/api/projects/{pid}/catalog/assets/secret.png").status_code == 404
    assert c.get(f"/api/projects/{pid}/catalog/assets/../dbt_project.yml").status_code in (400, 404)
    svg = c.post(f"/api/projects/{pid}/catalog/assets", json={"name": "a.svg", "data": base64.b64encode(b"<svg onload=x/>").decode()})
    got = c.get(f"/api/projects/{pid}/catalog/assets/a.svg")
    assert "sandbox" in got.headers["content-security-policy"] and svg.status_code == 200


def test_doc_blocks_list_create_and_replace(project):
    c, pid, folder = project
    m = manifest()
    m["docs"] = {"doc.shop.order_note": {"name": "order_note", "package_name": "shop", "original_file_path": "models/docs.md",
                                         "block_contents": "old text"}}
    (folder / "target" / "manifest.json").write_text(json.dumps(m))
    (folder / "models" / "docs.md").write_text("{% docs order_note %}\nold text\n{% enddocs %}\n")
    (folder / "models" / "schema.yml").write_text(
        "version: 2\nmodels:\n  - name: orders\n    description: \"{{ doc('order_note') }}\"\n")
    blocks = c.get(f"/api/projects/{pid}/catalog/docs").json()["blocks"]
    assert blocks[0]["name"] == "order_note" and blocks[0]["used_by"] == ["models/schema.yml"]
    assert c.put(f"/api/projects/{pid}/catalog/docs/order_note", json={"content": "new **text**"}).json()["created"] is False
    assert "new **text**" in (folder / "models" / "docs.md").read_text() and "old text" not in (folder / "models" / "docs.md").read_text()
    assert c.put(f"/api/projects/{pid}/catalog/docs/fresh_one", json={"content": "hi"}).json()["created"] is True
    assert "{% docs fresh_one %}" in (folder / "models" / "docs.md").read_text()
    assert c.put(f"/api/projects/{pid}/catalog/docs/bad-name", json={"content": "hi"}).status_code == 400
