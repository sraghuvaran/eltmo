

def test_declared_packages_are_read_from_packages_yml(tmp_path):
    from app import dataquality

    (tmp_path / "packages.yml").write_text(
        "packages:\n  - package: elementary-data/elementary\n    version: 0.18.3\n"
        "  - git: https://github.com/metaplane/dbt-expectations.git\n    revision: 0.10.9\n")
    got = dataquality.declared({"path": str(tmp_path)})
    assert got == {"elementary": True, "dbt_expectations": True, "dbt_utils": False}
    (tmp_path / "packages.yml").unlink()
    (tmp_path / "dependencies.yml").write_text("packages:\n  - git: https://github.com/elementary-data/dbt-data-reliability.git\n    revision: 0.18.3\n")
    assert dataquality.declared({"path": str(tmp_path)})["elementary"] is True
    assert dataquality.declared({"path": str(tmp_path / "missing")}) == {"elementary": False, "dbt_expectations": False, "dbt_utils": False}
