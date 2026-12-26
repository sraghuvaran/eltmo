# Job lineage

A job page and a job run page show the models the job's dbt steps cover as a lineage graph.

- **Job page**: what the job will run, coloured by its latest run.
- **Job run page**: how each model did in that run. While the run is live the graph updates every few seconds from the step logs.

How it works (`backend/app/joblineage.py`, `GET /api/jobs/{id}/lineage?job_run_id=`):

1. Each `build`, `run`, `seed`, `snapshot` and `test` step is resolved with `dbt ls`, in the environment's own checkout and
   with its target and variables, so every selector (`tag:daily+`, `path:`, `state:modified+`, excludes) means what it
   means at run time. dbt writes its cache to a temporary folder, so nothing in the checkout changes.
   The answer is cached by commit and selectors.
2. Edges come from the manifest. A `test` step shows the models its tests guard.
3. Finished steps use the stored per-model results; failed tests show on their model. Models a run never reached are
   "did not run"; models dbt skipped after an upstream failure are "skipped".

Limits: 600 models are drawn (the count of all is shown). Needs a manifest in the environment (run a job or `dbt parse`).
dlt steps and maintenance commands (`deps`, `run-operation`) have no models and are not drawn.
