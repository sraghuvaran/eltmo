# Changelog

Every release has a section: `## [x.y.z] - date`, an optional `Flags:` line, then what changed.
Flags tell you what an upgrade needs:

* `needs-migration`: the app database changes when this version first starts. Eltmo takes a
  verified backup first and refuses to go on if it cannot.
* `breaking`: something you rely on changes (a setting, an API, a file format) and you may have to act. Read the notes first.

A release without flags is safe to roll back to the version before it by starting the older image.
See docs/install.md, "Upgrading and rolling back".

## [Unreleased]

## [0.5.0] - 2026-12-30

Flags: needs-migration, breaking

The first public release of Eltmo. The versions below it were only used by its makers and have no tag or download.

The database gets new tables, for how much the AI features used, for governance reviews and progress, and for sprint releases and roll backs.

**Before you upgrade:** if `ELTMO_PASSWORD_LOGIN=false` is set, the server now refuses passwords instead of only hiding the form. Make sure an admin can sign in with single sign-on or GitHub first.

- **Lineage stays readable on a computer set to dark mode.** Its background, and that of the job graph, turned black while the rest of the app stayed light.
- **Govern > To do, Contracts and Products open faster** in a project with many models. They looked up dashboards and reports again for every table.
- **Home says "Everything is healthy" only when it is.** With warnings it says that nothing is failing and how many models are healthy.
- **Release notes keep the link to the pull request** when its title ends in `[skip ci]`, and leave the marker out.
- **Packages no longer suggests `calogica/dbt_date`**, which was taken off GitHub. `godatadriven/dbt_date` is its maintained successor.
- **Dates under a line chart in Explore no longer run into each other** at the two ends.
- **Start branch is safe for a new developer.** When it was the first thing somebody clicked, before they had opened Develop, the branch started in the checkout everyone shares.
- **Only admins choose an environment's Python packages**, as the docs say. The server also accepted them from developers, for Production too.
- **The setup guide makes a Development environment.** It made only the others, so everyone landed in a read-only one. It also suggests branches and connections by name, and can be tried again when one environment fails.
- **Every branch can be picked.** Projects added from a git URL knew only their default branch. Fetch mends the ones added before.
- **Clearer failures.** A broken contract says which columns do not match. A job whose pipeline is not merged yet says so. A run no longer refuses to start because "Run #-1" is still running.
- **Pull request checks say what broke**, in the comment on GitHub too, instead of only pointing at a log.
- **Job runs count right.** A finished run no longer shows models as waiting, or "2 of 1 steps".
- **Alerts, data triggers and deploy checks start at once** on a server that has just booted.
- **The Docker Compose service is called `eltmo`** (it was `studio`), so it is `docker compose logs eltmo`. Your data stays where it is. If you run Eltmo with Compose already, start it once with `docker compose up -d --build --remove-orphans`, or the old container keeps the port.
- **Security: templates in `profiles.yml` can no longer read the server's own secrets.** A developer could use one to read `ELTMO_SECRET_KEY` or run code in the web server. Only `env_var()` with your own variables works now, which is what a normal profile uses.
- **A slow DuckDB query now stops at the time limit.** A query from the SQL page or Explore kept running past the limit until it was done. It is now stopped, as on the other warehouses.
- **A public demo.** `ELTMO_PUBLIC_DEMO=on` makes a separate server where anyone can look around a sample project and query it, without an account. The app runs only while somebody uses it, and a monthly budget closes it. See docs/public-demo.md.
- **The sample project works on the first try.** It came with Elementary, which does not build on DuckDB, so its first build failed and it needed a download from dbt Hub. It now builds without either. The PostgreSQL demo still gets Elementary.
- **Home shows a finished run at once.** What is broken could be up to ten seconds behind the run that broke it.
- **A release for a sprint.** Releases > Sprints joins everything that reached Production between two days into one set of notes: new models, changed metrics, fixes, what is going away and what was rolled back. Leave changes out, edit the wording, share it in Slack, Teams or email. It also shows what is still in Staging.
- **Roll back a release.** Opens a pull request that undoes one release, or it and everything after it, and says which data stays as it is. The change does not return by accident: promoting or merging it again asks first.
- **Release notes list what a merged promotion carried**, also when it was merged with a merge commit, and arrive in Slack, Teams and email as news instead of an alert.
- **Every role checked, page by page.** What came out of testing the app as a Consumer, Viewer, Data steward and governance lead:
  - Masked values stay hidden in more ways of writing a query: `email.upper()`, `query('...')`, `summarize`, positional columns such as `#5`, structs and JSON made from a row. Functions that read files or other databases (`pg_read_file`, `dblink`, ...) are refused on the SQL page, and failing rows kept by Elementary are shown only to people who may see the real values.
  - Consumers can use their own Account page, sign up for a contract and confirm a deprecation notice. Whoever signed up can change or remove it, and so can data stewards; nobody else can take it over.
  - A model owned through its dbt group can be certified, and an exposure shows its dbt owner.
  - Pages no longer offer buttons the person would be refused, a metric's page starts on a tab with something in it, and a link to a report that is gone or not shared says so.
  - Settings shows the project's own dbt target while you view another environment, instead of that environment's.
  - The Permission changes report names the person, team, role or token of every change, and no longer leaves out roles that were taken away. It also covers who sees which pages, reports and unmasked values.
  - The Sensitive data inventory counts the owner of a dbt group as the owner.
  - A project admin no longer sees server-wide settings that would be refused.
  - AI can be opened to data stewards and up, and a new domain, team or owner can be the start of a known one.
- **Masking looks at the table, not only the name.** Tagging `customers.name` no longer hides `products.name`. Values are hidden instead of shown when governance data cannot be read or nothing is built yet, and ingestion test loads are masked. Admins choose the masked levels and who sees real values under Governance > Rules. See docs/governance.md.
- **See how governance connects.** Glossary terms can belong together (Net revenue is part of Revenue), and are explained in Explore and on data products. Governance shows the models, reports, dashboards and people each sensitive column reaches, raw source tables can be tagged in the app, and every domain has a page with its products, models, terms, contracts, people, open problems and the domains it reads and feeds.
- **A to-do list for governance.** Govern > To do shows what is yours, what nobody looks after and everything else. Change the owner, team, domain or status of many tables at once, say that a column is not sensitive, and look again at what is certified and who has access every 180 days. Admins can email people their open items, now or weekly (off by default).
- **A warning says what is wrong.** The health box on a Catalog page lists every problem with its reason, and See the checks also brings the checks into view on a phone.
- **Even text sizes.** What you type in a form is the size of the text around it, on a phone too, where it was larger. Labels, contract terms, Data quality numbers and the smallest notes now follow the same few sizes, and the contract form fits a phone.
- **Job steps fit a phone.** In the job form, Select, Exclude and Full refresh stand under each other with their own labels.
- **Saving a contract says so.** The "Saved to" message stays instead of disappearing when the saved file comes back.
- **No more false warnings about column types in contracts.** `numeric` and `DECIMAL`, or `text` and `VARCHAR`, are the same type under two names and now count as equal. Skipped tests no longer count as passed.
- **Edit data contracts as a form.** The YAML is one click away, and the form keeps comments and everything it does not show.
- **People are really told.** Owners, readers and contract consumers are emailed about deprecations and contracts, and the Deprecations page shows who was reached and who was not. Turn it off under Governance > Rules.
- **The Data access report covers every place data is read**, not only the SQL page and reports.
- **Send a Development job on.** A Development job has a **Send to Staging** button (or whatever comes after Development). It opens the job form there, filled in, and saving opens the pull request with the job's file. See docs/jobs-as-files.md.
- **AI with your own provider.** An admin connects the team's own Anthropic, OpenAI, Gemini, Azure OpenAI, Amazon Bedrock or any OpenAI-compatible service (Ollama, vLLM, a gateway) under Admin > AI, and turns it on or off for everyone, per feature and per project. Off by default; while it is off nothing is sent and no button shows. It explains failed runs, writes and explains files in Develop, drafts Catalog descriptions, turns a question in Explore into metrics and fields, and writes queries on the SQL page. It never sends rows of data, and never saves or runs anything by itself. See docs/ai.md.
- **Set up Eltmo in the app instead of with environment variables.** Admin > Sign-in has single sign-on, GitHub sign-in and who gets in; Settings has email, query limits, the update check and the Prometheus token; Runners and backups has the backup schedule. Changes count at once, without a restart. Variables you have set keep working until you save something else in the app. Secrets are stored encrypted. See docs/install.md, "Settings in the app and on the server".
- **Test single sign-on before you rely on it.** Test sign-in goes to your provider and back and says who came in, with which groups and as what. Password sign-in can only be turned off after an admin got in that way, and `ELTMO_IGNORE_SAVED_SETTINGS=true` opens the password form again if the provider breaks.
- **Create the first admin in the browser on any address.** The page asks for a setup code from the server's log, so `ELTMO_ADMIN_USER` and `ELTMO_ADMIN_PASSWORD` are optional now. Single-user mode has a button to turn sign-in on.
- **`ELTMO_PASSWORD_LOGIN=false` now really turns passwords off.** Before, it only hid the form.
- **Fixed: saving the group mapping dropped the groups for data stewards and consumers.** The form did not load them.
- **AI for data products.** Ask a data product a question and get a chart, made only from metrics of its own models, with the same access and masking as Explore. The form for a data product can suggest the models and write the texts; a person reviews and saves, and picks the owner. Models without docs get a draft from the page of the product. An admin can turn drafting off under Admin > AI. See docs/data-products.md.
- **A data product explains itself.** Its page has a business part (what it is for, who it is for, the questions it answers, what its metrics mean, known limits, links) and a technical part (what one row of each table is, how the tables connect, freshness and health, tests, contract, lineage). The form has fields for the business part, and Draft it offers a first version. See docs/data-products.md.
- **See and set up how the tables of a data product connect.** The connections come from semantic models, `relationships` tests and foreign keys. One that metrics cannot use yet can be set up from the page: you read the YAML change and save it.
- **Edit a model's labels from the Catalog.** Tags, dbt group and access level can be changed on the model page in Development, together with status, owner and the rest, under **Edit labels** (the button that was called Governance is now **Edit details**). It writes the YAML, shows which labels come from the SQL file or dbt_project.yml, and refuses a change dbt would not accept. See docs/governance.md.
- **See how the AI got to an answer.** Each answer lists what was sent along and shows the model's thinking as it comes, as far as the provider shares it.
- **An icon that moves while the AI works.** A small braided ring ripples wherever an answer is on its way, and stands still for people who turned motion off on their device.
- **A loading mark on every page.** The Eltmo logo builds itself while a page gets its data. Pages that stayed blank, or said there was nothing yet while the answer was still on its way (Projects, Run history, Audit log), now show it, and a list that cannot be loaded says why.
- **Teach the AI how your team works.** Instructions in `AGENTS.md` and skills in `.agents/skills`, both in the project's repository, with three open-source skills by dbt Labs ready to add.
- **Faster pages.** The first visit downloads about a twentieth of what it did: each page is a download of its own, and everything the app sends is compressed. The server keeps its database connections open, asks git far less, and reads the health of all tables in one query, so pages take less than half the time when the database is on another machine. Column lineage and the suggestions under Governance are worked out several times faster.
- **More complete column lineage.** Columns of models with nested queries that could not be traced before now are.
- **The rest of the old name is gone.** What DataKiln still named behind the scenes is now called Eltmo: the sign-in cookie, what the browser remembers, alert keys, stored passwords (`ELTMO_SECRET_...`), the variables a dlt pipeline gets, and log names. Nothing you have set up needs to change: people stay signed in, stored passwords and profiles that name them keep working, and an alert that is open now still closes.
  - Log lines come from `eltmo.*` instead of `datakiln.*`, and alerts sent to a webhook have keys that start with `eltmo-`. Change a log filter or a webhook that looks for the old name.
  - The code lives at `github.com/sraghuvaran/eltmo`. A clone made before the first public release cannot be updated to it: clone again.
  - Metrics are still named `datakiln` until you set `ELTMO_METRICS_PREFIX=eltmo`, so dashboards keep working.
  - Upgrade the web app before separate runners, as always: a newer runner reports row counts in a way an older web app does not read.

## [0.4.0] - 2026-12-24

Flags: needs-migration, breaking

Upgrades with one button, Reports, Explore, a new name and look, and fixes from walking the whole team workflow as every role. The database gets two new tables, for reports.

**Before you upgrade:** a Helm release from when the app was called DataKiln needs `legacyNames: true` in its values. Production jobs can now be run by admins only, so a script that starts one with a developer's token stops working. Developers can no longer approve their own glossary terms.

- **Upgrade with one button.** On a single server (Docker Compose or k3s) an admin presses Upgrade in Versions and upgrades. Running jobs finish first, the database and every file (uncommitted edits too) are backed up and checked, the new version starts, and if it does not work the old one comes back by itself, with the backup restored when needed. It needs a small service on the server: run `sudo ./deploy/updater/install.sh` once. See docs/install.md, "The Upgrade button".
- **Fixed: a new Kubernetes or single-VM install with the bundled database never finished starting.** The web app waited forever for a database that was already up.
- The backup taken before a database change is now really restored, into a temporary database, before the change goes ahead (PostgreSQL; needs a database user that may create databases, otherwise it is read through as before).
- **DataKiln is now called Eltmo**, with a new logo. Nothing you have set up needs to change: settings, the app's folder in a dbt repository, contract properties, request headers and backup files work under both names, and people stay signed in.
  - New files go into `.eltmo/` unless the repository already has `.datakiln/`. New contracts write `eltmo.*` properties. New backups are named `eltmo-*`.
  - The pull request check is reported as `Eltmo CI` and still as `DataKiln CI`, so a branch rule that requires the old name keeps working.
  - Metrics keep their `datakiln` names until you set `ELTMO_METRICS_PREFIX=eltmo`. PagerDuty and Opsgenie alerts now say `eltmo` as their source and tag; open alerts still close.
  - The install files (Docker, Helm, single VM, runner VMs) use the new name. An existing Helm release needs `legacyNames: true` in its values; `install.sh` on a single VM does this by itself. See docs/install.md, "Upgrading from DataKiln".
  - An Airflow file exported again uses `ELTMO_URL` and `ELTMO_TOKEN` and new task and asset names. Files you already exported keep working.
- **New look.** Lighter colors, rounded cards and slightly smaller text on every page. The sidebar is gone: seven areas (Home, Build, Run, Discover, Monitor, Govern, Setup) sit in a top bar, the pages of the open area are in a pane on the left that can be made narrow, and **All pages** lists everything. The project, your git branch and the environment are always in the top bar. On a phone the areas are at the bottom of the screen. Help, Setup guide and Sign out moved to the menu under your picture. Home opens with what needs attention, a map of every model colored by its state, the latest loads and runs. Develop shows the open model's state, inputs and users beside the code on wide screens. Page addresses did not change.
- **Explore** replaces the Metrics page. Drag dbt metrics and fields to rows, columns, values and filters, or tap them on a phone, and see a pivot table and chart right away. Totals are worked out by MetricFlow, so the total of an average is right. Filters offer the values to pick from; click a month to see its days; Back undoes a step. Save, share by link, download, or add it to a report. The page address, saved explorations and old links keep working. See docs/explore.md.
- **Report charts are made in Explore.** Add chart in a report opens the drag-and-drop page and puts the chart back in the report; clicking a chart of metrics opens it there again. The form stays for charts of a table or a query and for every other setting. Field groups in Explore fold away, and so does the whole list.
- Metric queries through the API and in Explore now mask sensitive fields for people who may not see them, as the SQL page does.
- **Reports (new).** Charts and tables written in markdown with Evidence, kept in the repository's `reports/` folder and viewed in Eltmo with its sign-in, environments, masking and audit log. See docs/reports.md. The Docker image grows by about 120 MB; `ELTMO_REPORTS=off` turns it off.
- **Reports use your dbt metrics.** A metric is defined once, in dbt, and any chart can show it: ratios, distinct counts, running totals and joined dimensions included, calculated by MetricFlow and masked like the SQL page.
- **Report builder.** Put a report together without writing code: every chart, table, map and layout block of Evidence, with a preview from real data. Tables take any number of rows, columns and values.
- **Filters in reports.** Viewers get dropdowns, multi-select, buttons, text search, date ranges, sliders and switches, and can click a chart to filter the others.
- Maps, custom charts and HTML blocks work in reports. `ELTMO_REPORTS_OUTSIDE=off` turns them off.
- **Report folders.** Folders inside folders, search, favourites, and renaming, moving, ordering and deleting reports from the page.
- **Reports open faster.** Answers are kept for 5 minutes (`ELTMO_REPORTS_CACHE_SECONDS`), edits show without restarting the report program, and it starts when you open the project.
- **Reports in lineage.** Each report follows the models and metrics it reads, down to columns. Pull request checks, data contracts, data products and deprecations list the reports a change touches.
- **Who sees which report.** Share a report or folder with teams and people. Developers change it in git (`reports/access.yaml`, reviewed in a pull request); admins can also change it in one environment at once, with an audit entry. One page shows who sees what and why, and what a person or team would find. Without any of this everyone who can open Reports sees all of them, as before.
- **Jobs in files can be deleted and configured from the app.** Delete opens a pull request that removes the file; variables and the alert webhook have their own panel on the job page. Renaming a job in its file keeps its history and variables.
- **Merges during a running job are no longer lost.** The branch move and any job-file changes are picked up when the run ends.
- **Resume from failure works again**, also when the failed run was itself a resume.
- An environment whose only job loads data now gets a manifest, so its Catalog and Lineage are not empty.
- Pipelines installed in their own environment find dlt when Eltmo itself runs in a virtual environment.
- Production jobs can be run, re-run, resumed and cancelled by admins only, on every path.
- Glossary terms are approved by a steward or project admin; developers can no longer approve their own.
- Users' names and emails, and teams, can be edited. Stewards can add and edit glossary terms on the page.
- A connection that an environment or job uses cannot be deleted. Deleting an environment, alert channel or project cleans up what belonged to it.
- **Viewers can run read-only SQL** in the environments they can see, with the same limits, masking and audit as everyone else, and save their own queries. To keep the page from viewers, hide it under Access > Pages in the menu (this hides the link only).
- **Masking follows renamed columns.** A sensitive column stays masked when a query renames it in a subquery, CTE, UNION or table alias, or selects the whole row. Queries that cannot be traced are masked completely.
- An action that fails now always shows why, instead of doing nothing.
- DuckDB queries no longer fail when two run at the same time.

## [0.3.1] - 2026-12-19
Flags: breaking

Safer defaults. Nothing in the database changes, so this release rolls back to 0.3.0 by starting the older image.

- **No open GitHub sign-up.** With GitHub sign-in on and no `DATAKILN_GITHUB_ORG`, a stranger can no longer create a viewer account. Set `DATAKILN_GITHUB_ORG`, or `DATAKILN_ALLOW_SIGNUP=true` to keep the old behaviour, or add people on the Users page first. An explicit `DATAKILN_ALLOW_SIGNUP` always wins.
- **No first-visitor admin on a public address.** The setup page and the first single sign-on user only become admin when the app is opened on localhost. On a server with a public address set `DATAKILN_ADMIN_USER` and `DATAKILN_ADMIN_PASSWORD` (or `DATAKILN_ADMIN_EMAILS`) and restart; `DATAKILN_ALLOW_OPEN_SETUP=true` brings the old behaviour back. Installs that already have an admin are not affected.
- **Forwarded headers are trusted only from the proxy.** The image no longer starts uvicorn with `--forwarded-allow-ips "*"`; it trusts loopback and private networks. Name your proxy with `FORWARDED_ALLOW_IPS` (or `DATAKILN_FORWARDED_ALLOW_IPS`); `*` is opt-in. If sign-in throttling sees every visitor as one address, or links come out as `http://`, your proxy sits outside those ranges: set the variable.
- **Script blocking (CSP) is on by default.** `DATAKILN_CSP=report` or `off` still work.
- Alert webhooks and BI calls connect to the address that was checked, so a DNS answer that changes in between (DNS rebinding) no longer gets past the private-network check.
- The container entrypoint prints which user it runs as. On Railway the `RAILWAY_RUN_UID=0` variable is no longer needed.

## [0.3.0] - 2026-12-19
Flags: needs-migration

First versioned release. Everything built so far is in it.

- The app database now has numbered migrations (`schema_version`). Existing databases are recorded as schema 1 the first time 0.3.0 starts.
- Before any migration on an existing database, DataKiln takes a backup, restores it into a scratch copy to check it, and stops (changing nothing) if that fails.
- An older DataKiln refuses to start on a database that a newer one changed in a way it cannot work with.
- Admin > Versions and upgrades shows this version, the latest release, the release notes, the schema state, the last pre-upgrade backup and any runner that is on a different version.
- Runners wait for the web app to migrate the database instead of migrating it themselves.
- Helm `appVersion` and the image tag follow the release number instead of `latest`.
