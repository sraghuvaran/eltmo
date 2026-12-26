# Versions and upgrades (admins)

Admin > Versions and upgrades shows installed and latest releases (PyPI, dbt Hub).

- **dbt Core and adapters** live in the image. The Dockerfile installs the newest release inside `DBT_PACKAGES`
  (default `dbt-core>=1.10,<2` ...); upgrade by rebuilding/redeploying, pin with the build argument.
  Per-environment dbt versions are not supported yet (would need a per-environment venv for dbt).
- **dlt and other Python packages** are pinned per environment in its central packages list. Pin/upgrade/remove
  edits that list; every change is kept (last 20) and can be restored. Builds on next run or Install.
- **dbt packages** (packages.yml, e.g. Elementary, dbt-expectations): Upgrade moves the range to the latest Hub
  release in the main checkout; commit and run `dbt deps`. Git is the rollback.

API: `/api/versions` (admin only). Changes are audited.

## Upgrading one environment at a time (pin file in the repo)

dbt Core and dlt versions for an environment come from `.eltmo/versions.txt` in the dbt repo
(requirements syntax, one file per branch):

```
dbt-core==1.12.8
dbt-postgres==1.10.0
dlt==1.5.0
```

- `dbt-*` lines: runs in that environment use a private virtualenv built from them (on top of the image's
  packages), created on first use and reused afterwards. No redeploy needed. With no `dbt-*` lines the
  image's dbt is used.
- Other lines (dlt, ...): added to the environment's central Python packages and win over a same-named line.
- Upgrade in **Development** (Admin > Versions): save the pins, run, fix any breaking models, commit. The
  bump reaches Staging and Production when their branches are merged, in the same change as the fixes.
  The page shows every environment's branch, dbt Core version and pins side by side; it never edits
  Staging or Production directly.
