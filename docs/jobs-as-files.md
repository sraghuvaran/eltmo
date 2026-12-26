# Jobs as files

What runs in Staging and Production is defined in the repo, so a change to it is reviewed on a pull
request like any other change. Development stays editable in the app.

## How it works

- A job in an environment above Development is a YAML file in `.eltmo/jobs/` on **that
  environment's branch**.
- When the branch moves (a merge), Eltmo reads the files and makes the environment's jobs match:
  new files add jobs, changed files update them, and a deleted file **pauses** its job (run history is
  kept; delete the paused job when you no longer need it). Admins can also press **Sync from repo** on
  the Jobs page.
- The app never changes a repo-managed job in Staging or Production directly (HTTP 409). **Edit** and
  **Delete** on the job's page open a pull request with the change to its file instead; it is live when
  the pull request is merged. Renaming a job that way keeps its run history and variables.
- A merge that lands while one of the environment's jobs is running is picked up when that run ends.
- Deleting an environment also deletes the jobs its files defined.
- In Development, jobs are saved in the app and do not show on the Git page. There are two ways to move one on:
  - **Send to Staging** on the job's page (it names the first environment after Development) opens the job form
    for that environment, filled in from the Development job. Saving opens a pull request with the job's file. If
    a job with that name is already there, the pull request changes it. Variables and the alert webhook are not
    copied, a job it runs after is matched by name, and the form lists models and pipelines the environment does not have yet.
  - **Save as file** puts the job in the same pull request as your models. The file is written into
    your workspace; commit it on the Git page and send it on from Deploy.

  Either way Staging gets the job when that merge lands, and Production when the Staging to Production pull
  request is merged (the GitHub review on that pull request is the approval).
- A bad file is reported (Sync result) and leaves other jobs alone.

## File format

```yaml
name: Nightly build            # unique per environment; the job's identity
description: Loads and builds the daily models
schedule: "0 6 * * *"          # cron, optional
timezone: America/Chicago      # default UTC
retries: 1                     # 0-5
retry_delay: 60
timeout_minutes: 90
notify_on: failure             # failure | always | never
enabled: true
pull_first: true
deps_first: false
run_on_change: true            # also run when the branch changes
data_triggers:                 # also run when new data arrives (see data-triggers.md)
  - {kind: dlt, pipeline: pokeapi}
  - {kind: source, source: raw.orders}
min_gap_minutes: 5             # at most one data-started run per this many minutes
publish_mode: wap              # build a hidden copy and swap it in only if all tests pass (safe-publishing.md)
run_after: [Load source data]  # jobs in the same environment, by name
alert_channels: [data-team]    # alert channels of the project, by name
steps:
  - command: dlt
    pipeline: pokeapi
  - command: build
    select: tag:daily
    full_refresh: true
    on_failure: continue
```

Not in the file, on purpose, because they can hold secrets: job variables and the alert webhook URL. An
admin sets them on the job's page under **Variables and alert webhook** (saved right away, no pull request).

## Turning it off

`ELTMO_JOBS_FROM_FILES=off` lets admins edit Staging and Production jobs in the app, for installs
that have no reviewed repo. The default is on.
