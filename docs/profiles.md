# Profiles and targets

dbt reads connection details from a **profile** in `profiles.yml`. Eltmo shows where that file comes from and lets admins edit it.

- **Which profile:** the `profile:` key in `dbt_project.yml` (the folder name if absent). A cloned project such as jaffle_shop uses `default`.
- **Which file** (first match wins): the profiles folder set in Settings; `profiles.yml` in the project folder; `DBT_PROFILES_DIR` on the server; `~/.dbt`; otherwise a file Eltmo creates and keeps itself.
- **Which target:** an environment's target, else a job's, else the project setting (developer workspaces), else the profile's own default. A stored target that is not in the profile is ignored (the profile default is used) rather than failing the run; setting one by name is refused and lists the valid targets.

Connections page > "Profile used by dbt" shows the file, why it was chosen, warnings (e.g. profile missing), and the target each environment and job resolves to. Admins can edit the whole file there: passwords and keys show as `********` (leave them to keep the stored value); plain-text secrets typed in are moved to the encrypted store and replaced by `env_var()` names.

API: `GET /api/projects/{id}/profile`, `GET|PUT /api/projects/{id}/profile/file` (admin).

## Editing: forms first, raw file as an escape hatch
The target forms on the Connections page are the normal way to change a connection (they know each adapter's fields and keep secrets in the encrypted store). The raw profiles.yml editor is for admins and is checked before it saves: valid YAML, the profile named in `dbt_project.yml` present, a valid default target, and every target carrying the fields its adapter requires. Any error refuses the save and leaves the file untouched. "Check" runs the same checks without saving; pick a target to also run `dbt debug` against it using the edited file (skipped with a note if dbt is not installed on the server). API: `POST /api/projects/{id}/profile/check`.
