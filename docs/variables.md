# dbt vars and environment variables

Eltmo passes dbt vars (`--vars`, read with `{{ var('x') }}`) and environment variables
(read with `{{ env_var('X') }}`) to every run. They can be set at several levels. A higher
level overrides a lower one.

## Where they are set

| Level | dbt vars | Environment variables | Who | Used by |
|---|---|---|---|---|
| Environment (Development, Staging, Production) | Environments page | Environments page | admins | everything that runs in it |
| Your own | Environments page, "Your dbt vars and environment variables" | same | each developer | your IDE runs and previews only |
| Job | a step's "dbt vars" | the job's "Environment variables" | admins | that job |
| One run | the run bar's `vars / env` fields | same (one-off, never stored) | developers | that run only |

## Precedence

dbt vars are merged key by key, lowest priority first:

1. the environment's dbt vars
2. your personal dbt vars (IDE only)
3. the job step's vars, or the ad hoc run's vars

So an environment with `{region: eu, mode: prod}` and a step with `{region: jp}` runs with
`{region: jp, mode: prod}`. (Before this change a step's vars replaced the environment's completely.)

Environment variables, lowest priority first:

1. the app host's own environment
2. the project's stored secrets (Connections)
3. the environment's variables
4. your personal variables (IDE only)
5. the job's variables (jobs only)
6. an ad hoc run's one-off variables

Names starting with `ELTMO_` or `DBT_STUDIO_` and a few that control how programs start
(`PATH`, `HOME`, `PYTHONPATH`, `LD_*`, `DBT_PROFILES_DIR`, ...) cannot be set.

## Secrets

Variables marked **secret** are encrypted in the app database (like connection passwords),
shown as `********` by the API and UI, and kept when you save the form with the mask.
A variable named `DBT_ENV_SECRET_*` is always secret.

Eltmo also removes secret values from run output. Every line of a run's log is scrubbed
before it is streamed or stored, as are the messages saved from `run_results.json` and the
output of IDE previews. This covers secret environment variables, stored project secrets, a
developer's own warehouse password, and one-off run variables. Limits: values shorter than 4
characters are not masked, and a secret that dbt transforms (for example base64) is not
recognised. dbt writes its own `logs/dbt.log` in the project folder; keep secrets out of
model SQL, because dbt renders `env_var()` into compiled code unless the name starts with
`DBT_ENV_SECRET_`.

Developers' personal variables exist only when sign-in is on. With sign-in off there is one
shared Development environment: edit its vars instead.
