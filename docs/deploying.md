# Environments, deploys and jobs: Dev → Staging → Production

Eltmo keeps three things apart:

| Concept | What it is | Who owns it | Runs anything? |
| --- | --- | --- | --- |
| **Environment** | Settings: a git branch, a connection to its own database, secrets, where runs execute | Admin | No |
| **Deploy** | Code moving to an environment's branch through a merged pull request | Developer opens, reviewer merges | No |
| **Job** | Steps (dlt loads, dbt commands) with a trigger, in exactly one environment | Admin (developers in Development) | Yes |

Merging a pull request never runs anything by itself. What runs in Staging and Production is the
jobs an admin sets up there, and each job run uses the latest code on the environment's branch.

## The flow for a change

1. **Start a branch.** On the **Deploy** page, *Your work* offers *Start branch*. It starts from the
   latest staging branch on GitHub, so your pull request holds only your change. If you are on
   `stage`, `prod` or `main` itself, the lane warns you and offers this.
2. **Develop.** Build models and dlt pipelines in Develop and test them in Development. If the
   branch changed `packages.yml`, the run installs packages (`dbt deps`) first.
3. **Pull request to Staging.** Back on Deploy, describe the change and press *Commit and open pull
   request to Staging* (or *Push and open…* when it is already committed).
4. **Merge.** Review it on GitHub or in the app, then merge (Staging lane, *Merge*). The code is now
   on `stage`. Staging's jobs run it next time they run, or right away if a job is set to run when
   the branch changes.
5. **Promote.** The Production lane lists what Staging has that Production lacks. *Promote Staging
   to Production* opens that pull request; merge it the same way.

### Sending one feature to Production

Promoting moves everything Staging has. To move one feature, use the list **Features in Staging, not in
Production** in the Production lane and press *Send to Production* on it. Eltmo builds a branch
`release/<feature branch>` from Production's current head that holds only that feature's file changes
(taken from the feature's merged pull request, so it doesn't matter whether the feature branch still
exists; the Deploy page never deletes it when you merge to Staging) and opens a pull request into
Production. Review and merge it as usual; Eltmo's PR checks run on it.

It refuses when a file the feature changed was also changed by another feature that Production lacks
(it names the files): send that one first, or promote all of Staging. A feature that uses a model from
another unpromoted feature without sharing a file is only caught by the PR check build. The list marks
features that share files with an earlier one. Needs GitHub API access (token or GitHub App), not a deploy key alone.

If the branch has a GitHub rule that needs an approving review, GitHub does not let the person who
opened the pull request approve it: a teammate approves it on GitHub, then merge.

### Undoing a release

*Run → Releases → Roll back* opens a pull request that undoes a release, and one for Staging when it still has the
change. See [release-notes.md](release-notes.md#roll-back).

## Environments

Under *Setup → Environments*. Each staging or production environment has:

- **Branch**: the git branch it runs (`stage`, `prod`).
- **Connection**: a database of its own. Saving is refused when another environment already writes
  to the same database (same host and database name), so a mistake in Staging can't touch
  Production data. Add a connection under *Connections* first.
- **Secrets and variables**: dlt source credentials and dbt vars for this environment.
- **Runner pool** (optional). There is no approval on job runs: the review is on the pull request.

## Jobs

A job has steps, one environment it runs in and its triggers. Teams create each environment's jobs separately there (Development in the app; Staging and Production as files, see [jobs-as-files.md](jobs-as-files.md)):

| Trigger | When it runs |
| --- | --- |
| Schedule | Cron, in a time zone |
| Run when the branch changes | Within a minute of a merge into the environment's branch (seconds when merged in the app). Off by default |
| After another job | When the jobs it waits for succeed |
| By hand | *Run* on the job page. Developers can run jobs in Development and Staging; Production needs an admin |
| API | `POST /api/jobs/{id}/trigger` with a token |

A dbt step can be set to **only what changed since the last successful run here**
(`state:modified+` against the environment's last manifest); the first run builds everything.
A typical Staging job: *run when the branch changes*, steps `deps` → `build` (only what changed).
A typical Production job: nightly schedule, steps `dlt` loads → `deps` → `build`.

A fresh environment checkout has no dbt packages, so start dbt jobs with a `deps` step.

## The Deploy page

*Run → Deploy* shows three lanes:

- **Your work**: your branch and its one next step (start a branch, commit and open a pull request,
  push more commits to an open one, or start the next branch once it merged).
- **Staging / Production**: the commit on the branch, open pull requests with *Merge*, what is
  waiting to be promoted, and each job that runs there with its last run. *Browse* opens that
  environment's catalog read-only.

## Packages in higher environments

Jobs install dbt packages for you. Before a job's first dbt step, Eltmo compares `packages.yml` (or `dependencies.yml`) in that environment's checkout with what was last installed there. If packages are missing or the file changed, it runs `dbt deps` first and shows it as its own run. Nothing is installed when nothing changed, and a job that already starts with its own `deps` step is left alone.

## Upgrading

Earlier versions deployed on every merge with a built-in *Deploy to …* job. Those jobs are now
ordinary jobs named *Build on merge: …*, switched **off**, with *run when the branch changes* and
`deps` → `build` (only what changed). Turn one on to keep the old behaviour for that environment.

## Docs refresh after every job run

When a job has run `build`, `run`, `seed`, `snapshot` or `compile`, Eltmo runs `dbt docs generate`
for that environment once the steps are done, whether they succeeded, partly failed or were skipped
over with "keep going". Catalog, Lineage and the other data pages for that environment then show the
latest models and columns. It appears as a last step on the run page. Jobs that already contain a
`docs generate` step, or that only load data or run tests, get no extra step. If the refresh fails, the
job keeps its own result and shows a warning. Safe-publishing jobs refresh after the swap.
