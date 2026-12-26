# Data contracts

A data contract is an agreement between the team that produces a table and the teams that read it. It
covers the columns and types, quality rules, how fresh the data stays, who owns it and where to ask. A dbt
model contract only checks column names and types when dbt builds the model. A data contract adds the rest
and keeps checking it.

Eltmo stores contracts as files in the repository, in the open
[Open Data Contract Standard](https://bitol-io.github.io/open-data-contract-standard/) (ODCS v3):
`contracts/<name>.yaml`. Other ODCS tools and the `datacontract` CLI read the same files.

* **Outbound**: a promise about a public or certified model that other teams and BI tools build on.
* **Inbound**: an agreement about what you receive, a dbt source or a dlt pipeline. It catches an upstream
  breaking change before it breaks your models, and says who to contact.

The direction and the thing a contract covers are two ODCS `customProperties`: `eltmo.direction`
(`inbound` or `outbound`) and `eltmo.target` (a dbt unique id such as `model.shop.orders`, or
`dlt:<pipeline>`).

## Creating one

Data contracts page, **New contract**, or **Not covered yet** for public and certified models, sources and dlt
pipelines that have none. Eltmo drafts the contract from what it knows: columns and warehouse types,
`not_null` and `unique` tests (as `required` and `unique`), `accepted_values` tests (as `invalidValues`
rules), sensitivity tags (as `classification`), owner, team and domain from governance, source freshness or an
existing freshness SLA, and a row count rule from the latest profile. Add a `support` channel, review, save.

The file is written to your workspace; commit it from the Git page.

A contract is edited as a **form** or as **YAML** (**Terms of the contract** on its page). The form covers status, version, domain,
owner, team, purpose, limits, support, freshness, and per column its type, meaning, sensitivity and simple rules. It writes into
the same file and leaves what it does not show as it is: other ODCS fields, SQL rules and comments. Rules it cannot show are listed
as "changed in the file". The version check is the same for both.

## What is checked

| Group | Source of truth |
| --- | --- |
| Schema | Each column exists with a compatible type (dbt docs, warehouse catalog, or the dlt schema). `required` and `unique` are proven by dbt tests or the latest profile. |
| Quality rules | ODCS `library` rules (`rowCount`, `nullValues`, `missingValues`, `duplicateValues`) against the latest profile; `invalidValues` against the model's `accepted_values` test; `sql` rules run read-only in the warehouse (`{table}` and `{column}` are filled in). |
| dbt tests | Latest results of every test on the model, so Elementary and dbt-expectations tests count. |
| Freshness | `slaProperties` `freshness` against the source's last load, the newest value of the `element` column, the last successful build, or the pipeline's last load. Other SLAs are recorded, not measured. |
| Hygiene | Owner, support channel and purpose are set. |

Results are stored per environment. A contract is **breached** when an error-level check fails, has
**warnings** when something is unproven or only warning-level, and is **keeping its promise** otherwise.
Contracts are checked on a schedule (default hourly, in every environment, or in one you choose) and with
**Check now**, in the environment you are viewing. For an `active` contract, a new breach pages the alert channels chosen in Settings, naming its
owner, registered consumers and the environment, and a resolve is sent on recovery. Each environment is its own
incident, so Staging recovering does not resolve a page about Production.

Schema checks read the columns and types the warehouse has now, so a catalog older than the last build does not hide a
missing column. An inbound contract on a dlt pipeline that this workspace or environment never ran itself is read from what
dlt recorded in the warehouse (`_dlt_version` and `_dlt_loads`). A freshness SLA with an `element` reads the newest value of
that column from the warehouse; seconds since 1970, such as dlt's `_dlt_load_id`, count as a time.

## Versions and change control

Versions are semantic. Eltmo compares the old and new file from the consumer's side. Breaking: a column or
table removed, a type changed, `required`/`unique` dropped, a rule or SLA loosened or removed, or the contract
deprecated. Saving a breaking change to an active contract without a new major version is refused. A
published (`active` or `deprecated`) contract that changes tells the project's email and webhook channels, never
a pager.

**Pull request CI** reads the contracts of the pull request and, for active ones, fails the commit status until a
project admin approves when:

* a promised table or column is gone or has another type in the pull request's manifest,
* a contract file was removed,
* a breaking contract edit skips the major version (compared with the base branch).

Compatible and major changes appear in the pull request comment with the consumers to tell. Turn this off with
"A pull request that breaks an active contract needs a project admin" in Settings.

## Consumers

Anyone who can open the project can **Sign up as a consumer** of a contract (a team, dashboard, pipeline, model),
with a contact, the columns they use and the version they rely on. Models that read the contracted node in dbt
are suggested for one-click sign-up. A consumer must **acknowledge** a new major version; the contracts list
shows how many are waiting. Whoever signed up can change or remove the entry, and so can data stewards, developers and
admins.

## datacontract CLI (optional)

If `datacontract` (`pip install datacontract-cli`) is on the server's path, the contract page can lint a contract
and export it as JSON Schema, SQL, dbt, Avro, HTML, Markdown, Great Expectations or Soda. Eltmo's checks do
not need it.

## API

`GET/POST /api/projects/{id}/contracts`, `GET/PUT/DELETE .../contracts/{name}`, `POST .../contracts/generate`,
`.../validate`, `.../check`, `.../{name}/check`, `.../{name}/consumers`, `GET/PUT .../contracts/settings`,
`POST .../contract-consumers/{id}/acknowledge`.
