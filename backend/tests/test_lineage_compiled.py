"""Column lineage must survive a manifest.json that carries no compiled SQL."""
from pathlib import Path

from app import lineage


def test_compiled_sql_falls_back_to_target_compiled(tmp_path: Path):
    f = tmp_path / "compiled" / "shop" / "models" / "m.sql"
    f.parent.mkdir(parents=True)
    f.write_text("select 1 as a")
    node = {"package_name": "shop", "original_file_path": "models/m.sql"}
    assert lineage._compiled_sql(tmp_path, node) == "select 1 as a"
    # the manifest's own copy wins when present
    assert lineage._compiled_sql(tmp_path, {**node, "compiled_code": "select 2"}) == "select 2"
    # nothing to read
    assert lineage._compiled_sql(tmp_path, {"package_name": "shop", "original_file_path": "models/x.sql"}) is None
