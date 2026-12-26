"""Repo-pinned dbt/dlt versions (.eltmo/versions.txt)."""
import pytest

from app import dbtver


def test_pin_file_roundtrip(tmp_path):
    out = dbtver.write(tmp_path, "dbt-core==1.9.0\nDLT==1.5.0 # note\ndbt_postgres>=1.9\n")
    assert "dbt-core==1.9.0" in out
    assert dbtver.dbt_pins(tmp_path) == ["dbt-core==1.9.0", "dbt_postgres>=1.9"]
    assert dbtver.python_pins(tmp_path) == ["DLT==1.5.0"]
    dbtver.write(tmp_path, "")
    assert dbtver.dbt_pins(tmp_path) == [] and not dbtver.path_of(tmp_path).exists()


def test_rejects_bad_lines(tmp_path):
    with pytest.raises(dbtver.PinError):
        dbtver.clean("not a requirement!!")
    with pytest.raises(dbtver.PinError):
        dbtver.clean("foo @ https://x/y.whl")


def test_repo_dlt_pin_wins_over_central(tmp_path):
    dbtver.write(tmp_path, "dlt==1.6.0\n")
    assert dbtver.merge_python("requests==2.0\ndlt==1.2.0", tmp_path) == "requests==2.0\ndlt==1.6.0"
    assert dbtver.merge_python("a==1", tmp_path / "none") == "a==1"


def test_no_pins_uses_image(tmp_path):
    assert dbtver.executable({"path": str(tmp_path)}) is None
    assert dbtver.ensure({"path": str(tmp_path)}) is None
