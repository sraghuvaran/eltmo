# Environments, the picker and roles

A single **Environment** picker in the top bar chooses which environment the **data pages**
show (Catalog, Lineage, SQL, Metrics, Monitor, Govern, plus the Jobs and Runs lists). It lists only the
environments you can see and is hidden for people who can see just one. Pages about your own work and
about moving code (Develop, Git, Deploy) ignore it; see [What follows the picker](#what-follows-the-picker).

- Automatic choice: developers and admins start in Development (their own workspace); everyone else in
  Production, else Staging if it was deployed. The choice is remembered per project.
- Staging and Production are read-only views of what their jobs last built.
- The git branch sits beside the environment in the top bar, as its own control; you choose the branch you work on inside Development.

## Roles

`consumer < viewer < steward < developer < admin`, set globally, per project or per environment.

A **Consumer** is a business user. They see Production only and get a shorter menu: Catalog, Lineage,
SQL, Metrics, Dashboards and Glossary, plus the Monitor and Govern pages (read-only). Build, Version
control and Run (Git, Develop, Jobs, Runs, Deploy) are hidden and refused. SQL is read-only, masked for sensitive columns and every query is
audited. The server enforces this (`auth.consumer_ok`): any other route, or any other environment, is
refused. The environment list for a consumer contains only Production, with no connection or variable
details. SSO groups can map to it (`ELTMO_OIDC_CONSUMER_GROUPS`).

A **Viewer** looks at everything in the environments they may see and can run read-only SQL there, with the same masking, limits and audit, and save their own queries.

A **Steward** is a viewer who may also edit governance metadata (owners, status, certification, PII tags, glossary, deprecations) in any environment, Production included, without access to code. Their edits are audited and saved as an overlay on the YAML; code, schema and checks still change through pull requests.

Typical setup: developers are developers in Development and viewers in Production; admins and super users
manage Staging and Production; business users are consumers.

## Single-environment installs

Set `ELTMO_ENVIRONMENT=development|staging|production` (also `dev`, `stage`, `prod`) and an install
serves only that environment. The same image can run three times: a Dev install where developers write
code, and Staging and Production installs for admins and business users.

- The environment picker is replaced by a label; the browser cannot ask for another environment.
- Only that environment is listed, and a Staging or Production install is read-only for code (Develop,
  Ingestion, Code quality, Git and Deploy are hidden, and file and Git writes are refused). Admins still manage
  jobs, schedules, glossary and alerts there. The Jobs page and job history list only that environment's jobs.
- Each install has its own app database, users, SSO and backups. Point each at its own environment's
  branch, connection and runner pool, and give business users the Consumer role on the Production install.
- Not covered yet: copying glossary, alert channels and SLAs between installs (the glossary can be
  exported to and imported from YAML on its Glossary page); owners, PII tags and contracts already move
  with git.

## Pages in the menu per role and environment

Admins open **Access > Pages in the menu** to choose which pages each role sees in Development, Staging and Production. The defaults hide Develop, Code quality and Git from viewers and developers in Staging and Production (code is written in Development), and show everything to admins. Consumers are still limited to Discover, Monitor and Govern. The choice is saved per project (`GET/PUT /api/projects/{id}/page-access`, admin to change) and only shows or hides links. What someone can change is still decided by their role, and Staging and Production stay read-only for code. Admins always keep Access and Settings.

### Settings do not follow the picker

App settings (Users, Teams, SSO, Runners, Limits, Versions, tokens) have no project, so the picker never touches them. Project settings (Access, Pages in the menu, Connections, the list of Environments, Governance and Contracts settings, project limits, profiles.yml, BI connections, templates, alert channels, CI and cost settings) belong to the whole project: the server ignores the picked environment for them, so they answer to the person's project role and are never read-only because Staging or Production is being viewed. In the menu, Access, Connections, Settings and Environments also use the project role. Only per-environment pages (Jobs, Deploy, Packages, versions, variables and secrets, data views) follow the picker.

## Choosing your environments

A team picks the layout that fits: Development and Production, Development, Staging and Production, or more steps in between such as QA and UAT. A project has one Development and one Production, and any number of pre-production environments (kind Staging, any name). On the Environments page admins set the order of the ones in between with the arrows; code is promoted along that order, ending at Production. The Deploy lanes, the "promote from" step and the target of new pull requests all follow it. With only Production, work starts from and sends its pull requests straight into Production's branch.

- **Consumers** read Production, plus any other environment an admin granted them by name on the Access page.
- **Pages in the menu** are set per environment, not per kind.
- **`ELTMO_ENVIRONMENT`** takes `development`, `staging` or `production` (staging is the first pre-production environment), or the name of any environment, for example `qa`.
- The onboarding wizard offers both common layouts and lets you add more environments.

### Switching environments pulls the latest code

When someone picks Staging, Production or any other deploy environment, the app fetches that branch and brings the environment's checkout up to date, then shows "Pulling the latest code…", "Updated to <commit>" or "Up to date" under the picker. The page reloads its data when new code arrived. It is skipped while a job of that environment is running (it builds a pinned commit). The same refresh also runs, at most every 20 seconds, on requests that view the environment. API: `POST /api/environments/{id}/refresh`.

### Which routes follow the picker

Every route under `/api/projects/{id}/` is declared in `auth.py` as either project-wide (`PROJECT_WIDE_SEGMENTS`: settings and setup, such as Access, Connections, Environments, deploy keys and GitHub access, profiles.yml, limits, BI connections, templates, alert channels, personal credentials and variables) or per environment (`PER_ENV_SEGMENTS`: code and data). Project-wide routes, every `.../settings` route, and any other admin route not listed as per environment answer to the person's project role, never to the picked environment, and are not read-only when Staging or Production is picked. A test fails when a new endpoint is in neither list, so a new setting cannot start depending on the picker. On the page side, settings forms inside data pages use `canProject` instead of `can`.

### What follows the picker

The picker chooses which environment you look at: Catalog, Lineage, SQL, Metrics, Monitor and Govern pages, Jobs and Runs show the picked environment. Pages about your own work and about moving code ignore it:

- Develop, Code quality and Git always open your own branch in Development.
- Deploy shows every lane; its actions (open a pull request, merge, promote, run a job) work whatever is picked.
- Jobs and Runs follow the picker: Development shows workspace runs; another environment shows its own jobs and the commands they ran. A job or run page switches the picker to its own environment. A job runs in exactly one environment, like a dbt Cloud job: a new job belongs to the environment picked in the top bar, and teams create each environment's jobs separately in that environment (there is deliberately no copy from a lower environment to a higher one). Jobs saved earlier with several environments were split into one job per environment on upgrade, each keeping its own run history.

To look at Staging or Production, press Browse in that lane on Deploy.

### Who may merge

Each environment after Development has a "Who may merge" setting (Environments page): developers and admins, or admins only. By default developers may merge into every environment before Production and only admins into Production. GitHub's branch rules, such as required reviews, still apply on top.

### Before you send a change

The Your work lane on Deploy warns when dbt files on your branch changed after your last successful `dbt build` or `dbt run` in Development. It is a warning only: you can still open the pull request.

Pull requests opened through the Eltmo GitHub App show the app as the author on GitHub, so Eltmo adds "Opened in Eltmo by <name>" to the description and shows that name in its lanes.
