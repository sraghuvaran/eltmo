# Governance: ownership, sensitive data, contracts, certification

Everything is stored in your dbt project's YAML, so it is reviewed and versioned in Git like the rest of the code.
Eltmo reads it back from `manifest.json`, checks it, and edits the YAML for you from the Catalog and Governance pages
(changes land in your workspace; commit them from the Git page).

## Ownership

```yaml
models:
  - name: dim_customers
    meta: {owner: ana@example.com, team: growth-analytics, domain: customer}
```

A dbt `group` owner also counts as the owner. Models without an owner, team or domain are listed on **Governance**,
cost points on the **Health** scorecard (owner 9, team 3, domain 3 of the 15 ownership points) and show in the
"No owner" filter in the Catalog. Which of the three are required is a setting.

## Tags, group and access

In Development, press **Edit labels** next to the labels at the top of a model's page (or **Edit details**, the same form)
to change its status, tags, dbt group, access level, owner, team, domain and column sensitivity. Tags, group and access are
written under `config:` in the model's YAML, and dbt then reads the project again so the Catalog shows the change.

dbt also takes these from `dbt_project.yml` (for a folder) and from `config()` in the SQL file. Tags from all three add up,
and the form lists the ones set elsewhere, which are changed there. For group and access the SQL file wins over the YAML,
which wins over `dbt_project.yml`; a value set in the SQL file is shown but locked.

Eltmo refuses a change that would break the project: a group that does not exist, a private model that is read from outside
its group, or a model that reads a private model of another group.

Staging and Production are read-only for these three, because they are code: jobs select models by tag, and a group or access
change can stop other models from being built. Send the change with a pull request. Status, owner, team, domain and
sensitivity can be changed there directly (see "Data stewards" below).

## Sensitive data

```yaml
columns:
  - name: email
    meta: {sensitivity: pii}   # public | internal | confidential | restricted | pii
```

(`tags: [pii]` and `meta: {pii: true}` work too.)

* **Suggestions.** Governance lists untagged columns that look sensitive, from their names (email, phone, ssn, address,
  date of birth, card number, salary, ...). Tick "check a sample of values" to also read up to 50 rows per table and match
  patterns such as email addresses and card numbers; only the pattern is reported, never the values. Click to tag.
* **Flow.** A column fed unchanged by a sensitive column is sensitive too, even when nobody tagged it. Column lineage
  shows 🔒 (tagged), 🔓 (carries it untagged) and ◔ (calculated from it, so it may no longer be sensitive).
  Models that carry untagged sensitive data are flagged.
* **Masking.** Everywhere data is shown (SQL page, Explore, reports, metrics, IDE and catalog previews, profiles, failing
  rows, ingestion test loads), values of columns at a masked level (default pii, restricted, confidential) are replaced with
  `•••• masked` unless you are a project admin, or you or one of your teams is chosen under Governance > Rules > What is
  masked. A column built from a masked one is masked too, also after a rename in a subquery, CTE, UNION or table alias
  (`email as e`), or as part of a whole row; only counts are shown.
  * Only the tables a query reads count, so tagging `customers.name` does not hide `products.name`. In a query that joins
    both, both are hidden.
  * A model also hides every name that is sensitive in anything it is built from, because column lineage cannot follow every
    query. Tag the model's own column `public` or `internal` when it no longer holds sensitive data.
  * It never fails open: a query that cannot be traced, or a project whose governance data cannot be read, is masked
    completely. Before the first build, the tags in the YAML files and names that look sensitive count.
  * Filtering on a masked column (`where email like ...`) still works. Masking works on the result of a query, so it is a guard
    against accidents, not a replacement for warehouse permissions: grant the app's database user only the access it
    should have.

* **Raw tables too.** Sources can be tagged like models: on their Catalog page, from the suggestions, or by a steward in any
  environment. In Development the tag is written where the source is declared.
* **Where it goes.** Governance lists every tagged column from the first table it is in, with the models it is copied or
  calculated into, the reports and dashboards that show it, and the people who queried a table that holds it (and whether
  they see the real values). A column tagged `public` or `internal` further on ends the way there.

## Domains

A domain is a name that models, sources, data products, terms and contracts carry; there is nothing to set up. Governance
lists them, and each has a page with everything in it: products, models, terms, contracts, owners and stewards, what needs
work, and which domains it reads from and feeds. Names that differ only in case are one domain, and a contract without a
domain counts with the table it is about.

## To do

**Govern > To do** is every open item in one list, worked out from the project each time, so an item disappears when it is
done, wherever that happens: a missing owner, team or domain, columns that look sensitive or carry sensitive data untagged,
broken contracts, consumers who have not acknowledged a version, active data products that lack something, draft terms,
models that read something deprecated, and reviews that are due.

* **Mine** is what names you or one of your teams as owner or data steward, plus the domains and teams a steward was given.
  Approving terms is for stewards, reviewing access for project admins. **Nobody's** is what has no owner or steward.
* **Many at once.** Tick tables here or on Governance and give them the same owner, steward, team, domain or status. In your
  branch that is written into the YAML files; a steward's change is kept in the app. One that is refused (certifying a
  model without a description, a table outside a steward's domains) does not stop the others, and is listed with the reason.
* **Not sensitive.** A column that only looks sensitive can be waved away, for every environment. Governance lists those under
  the suggestions, to suggest one again.
* **Reviews.** Certified models, active data products and approved terms come back every 180 days, and so does everybody who
  has access to the project. **Still right** moves the date on; certifying, activating or approving counts as a look too. The
  two periods are set at the bottom of the page (never, or up to three years). What was certified before an upgrade starts
  counting that day; people count from when their account was made. An overdue review changes nothing by itself: the model
  stays certified until somebody says otherwise.
* **Reminders.** An admin can email everybody their own open items, now or once a week (off by default, needs email).
  The weekly one is about the last environment of the project, usually Production.
* **Progress.** Once a day Eltmo counts the models with an owner, in a domain and certified, and the open items, per environment.

## Who is told

Owners, readers and contract consumers are emailed about deprecations, broken contracts and new contract versions
(rule "Email owners, readers and contract consumers", on by default; needs email under Settings). A name is looked up as an
account (username, email or full name) or a team. An address without an account is used only when its domain is one your
accounts have; others are listed as not reached, because contacts are typed by hand. The Deprecations page shows who was
emailed, who was not and why, and can try again. Alert channels are told as before.

## Contracts and change control

Use dbt's own `access: public`, `contract: {enforced: true}` and `versions:`. Governance flags public models without an
enforced contract. In pull request CI, Eltmo compares your branch with production and flags changes that break a
public or contracted model that others read: columns removed, column types changed, the contract switched off, access
narrowed, a published version edited, or the model removed. When a public model is affected (or it has more than one
reader) the commit status turns red and the pull request comment says so, until a **project admin** presses
"Approve these breaking changes" on the CI run page. Better: publish a new version and put a `deprecation_date` on the
old one. Turn the approval requirement off in the governance settings.

## Certification

```yaml
meta: {certification: certified}   # certified | draft (default) | deprecated
deprecation_date: 2027-06-30        # dbt's own field; once passed, the model counts as deprecated
```

Badges show in the Catalog and on the model page. A project admin certifies; the model must have an owner, a
description, at least one test and, if public, an enforced contract. Models that read a deprecated model get a warning on
their page and on Governance.

## Data stewards and changes in Production

Models, data products and contracts are files, so anything that changes what is built or checked (schema, models, checks,
the terms of a contract) goes through a pull request. Governance fields are not code, so they can be changed in any
environment, Production included, without one.

The **data steward** role sits between viewer and developer. A steward has no code or Develop access. They can change,
from the model page and the data product page:

* a model's owner, steward, team, domain, certification, deprecation date and column sensitivity (PII tags);
* a data product's status, owner, steward, team and domain;
* the glossary (create, edit, approve terms) and contract consumers (sign up, acknowledge, change or remove any of them).

Developers and admins can do the same. Certifying still needs an owner, a description, a test and, for public models, an
enforced contract. These changes are kept in the app (table `metadata_overrides`) as a layer on top of the YAML, take
effect straight away in every environment, and are recorded in the audit log with who and when. The YAML is the default: a
field set in the app wins until someone reverts it (the model page and Governance > Data stewards list every one with the
YAML value and a Revert button). Setting a field to what the YAML says removes the override, so later YAML changes keep
flowing through. Admins can limit a steward to some domains or teams on the Governance page (an unlimited steward covers
everything). Give the role on the Access, Users or Assignments page, or map an SSO group to it.

## API

`GET .../todo`, `POST .../todo/not-sensitive` (columns: unique_id and column; dismissed), `POST .../todo/review` (what: node,
product, term or user; keys), `POST .../todo/remind`, `GET .../access/review`, `POST .../catalog/node/governance/bulk` (YAML) and
`POST .../metadata/bulk` (in the app): items (uid, columns) plus owner, steward, team, domain, certification.

`GET .../usage/sensitive?days=`, `GET .../governance/domains`, `GET .../governance/domains/{name}`.

`PUT .../metadata/node` (uid, owner, steward, team, domain, certification, deprecation_date, replaced_by, columns),
`PUT .../metadata/product` (name, status, owner, steward, team, domain), `POST .../metadata/clear` (kind, key, field),
`GET .../metadata/overrides`, `GET|PUT .../stewards` (per-steward domains and teams).


`GET /api/projects/{id}/governance`, `GET|PUT .../governance/settings` (`masked_levels`, `unmask_user_ids`, `unmask_team_ids`, `email_people`, `review_days`, `access_review_days`, `remind_weekly`, ...), `GET .../governance/suggestions?sample=`,
`PUT .../catalog/node/governance?uid=` (owner, team, domain, certification, deprecation_date, tags, group, access, columns),
`GET .../catalog/node/labels?uid=` (tags, group and access with the file that sets each),
`GET .../lineage/sensitivity`, `POST /api/ci/runs/{id}/approve-breaking`.
For other features that show data values, call `governance.apply_mask(project, user, result, sql, dialect)`.

See also [Data products, usage and deprecations](data-products.md).
