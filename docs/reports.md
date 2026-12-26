# Reports

Reports are pages of charts and tables written in markdown and SQL with [Evidence](https://evidence.dev), an open
source (MIT) reporting tool. Eltmo runs Evidence for you: there is nothing to install or sign in to.

Open **Reports** (Discover). It follows the environment picker, so Production shows Production data
and Development shows the reports in your own branch, including edits you have not committed.

## Make a report

1. In Development, open **Reports > New report** and name it. Pick a model for a starter page, or leave it empty.
2. The report opens for editing. **Add chart** opens [Explore](explore.md), where you drag dbt metrics and fields together;
   **Add to report** brings the chart back. **Add something else** lists everything a report can hold: more kinds of
   charts, charts of a table or a query, filters for viewers, layout, text, maps and your own code. Each has a form, and
   a preview from real data.
3. Commit the report and send it to Staging and Production from **Deploy**, like a model.

**Edit report** opens a report again. The list on the left is the page, from top to bottom: click a line to change it (a chart
of metrics opens in Explore; **All settings** in its menu opens the form), drag it or use its
menu to move, duplicate, put it beside another or remove it, and **Undo** to take back your last changes. The file is the only copy, so a page written by hand can be changed here too, and **Edit file** opens the same page in
Develop. Anything without a form can be changed with **Edit as text**.

### Charts and tables

A chart reads **dbt metrics**, **a model** or **a query** you wrote on the page. Changing the type of a chart keeps what
it shows. To group by several fields, use a table: add as many **rows**, **columns** (a pivot) and **values** as you need.
A **Combined** chart puts bars, lines and areas together. Every setting Evidence has for a chart is in the form, under
*Title and notes*, *Filters and period* and *Appearance*.

### Filters for viewers

Everyone who opens the report can use them, and the address remembers what they chose:

| Filter | What it does |
| --- | --- |
| Dropdown, buttons, radio buttons, tabs | Pick one value, or several, of a column |
| Text search | Shows what contains the typed text |
| Date range, period | Limits a date |
| Slider, number range | Limits a number |
| On/off switch | Applies a condition you choose |
| Day, week or month | Changes the time step of the charts |
| Compare with | Compares numbers with an earlier period |
| Filter by any column, clickable lists | Viewers choose the column themselves |

A new filter goes to the bar at the top. Under **Charts that follow it**, tick the ones it changes.

**Clicking a chart filters the others** is on for new reports: a click on a bar, slice or row filters the rest of the
page by it, and a second click clears it.

### Layout

Put blocks side by side, or in tabs, sections that open, pop-ups and callouts. **Report settings** has the width of the
page, cards, a table of contents and automatic refresh.

## Keep reports in order

The list on the left has folders inside folders, a search, and a star on each report for your own favourites. In
Development, the menu of a report or folder renames, moves, reorders and deletes it, and dragging a report onto a folder
moves it there. A move also updates links to the report in other reports, and who may see it goes along.

These are changes to files, so they reach Production like any other change. A folder is a folder under `reports/pages/`;
its name and place are in `reports/folders.yaml`. A report's name and place are `title` and `sidebar_position` in its page.

**Delete a report** from **More** at the top of the open report, or from the menu of its line in the list. Developers and
admins can do it, in Development. The file goes from your branch, and the Git page can bring it back until you commit.
Commit and send the change from Deploy to remove the report from Production too.

## Metrics: defined once, in dbt

Reports use the metrics of your dbt semantic layer. There is no second definition to keep in step:

```markdown
{% big_value metric="revenue" /%}
{% line_chart metric="revenue" series="order__status" date_grain="month" /%}
```

Every number is calculated by MetricFlow at the detail the chart asks for, so every kind of metric works, and shows the
same value as the Explore page and the Semantic Layer API: ratios (never averaged again), counts of distinct people,
running totals, growth against an earlier period, and dimensions of joined models. Totals and subtotals in tables are
calculated on their own, not added up. Label and description come from dbt; set `meta: {format: usd0}` in the metric's
`config` to give it an [Evidence format](https://docs.evidence.dev).

In SQL, the metrics are the table `semantic.metrics`, with `metric_time` and the dimensions as columns:

```sql
select date_trunc('month', metric_time) as month, customer__region, max(revenue) as revenue
from semantic.metrics
where metric_time >= date '2026-01-01'
group by 1, 2
```

- Write `max(metric)` around a metric. The value is already calculated; `max` only satisfies SQL.
- Group by a dimension or its day, week, month, quarter or year. Weeks start on Monday. Filter a metric with `having`.
- To join a model or calculate further, put the query in a `with` or a subquery first.
- What cannot be answered correctly is refused with the reason, for example a dimension the metric does not have.
- Evidence's own `reports/metrics/*.yaml` files are not used.

After changing a metric, build the project (or run `dbt parse`) in that environment.

## Read models directly

```markdown
{% big_value data="dbt.orders" value="sum(amount)" title="Revenue" /%}

{% bar_chart data="dbt.orders" x="order_date" y="sum(amount)" date_grain="month" /%}
```

**Write `dbt.<model>`** for a model, seed or snapshot. Eltmo replaces it with the table that environment built, so the same
file works in every environment. A real `schema.table` name also works, but it is the same everywhere.

Pages, `queries/*.sql`, `partials/` and `theme.yaml` follow Evidence's own layout inside `reports/`. The components are
described in [Evidence's documentation](https://docs.evidence.dev). The first page is `home.md`, else `index.md`.

## Who sees what

- **Consumers** can open reports in the environments they may see (Production by default). An admin can hide the
  page per role and environment under **Access > Pages in the menu**.
- Queries run as on the SQL page: read-only, with sensitive columns masked for people without access, stopped after
  the SQL time limit, and written to the audit log. They also count in Usage.
- Someone who can open reports in an environment can read, through the browser, whatever the SQL page would let
  them read there. A report is not a way to show only part of a table.
- Evidence itself never gets a database password or any Eltmo setting. It listens inside the server only and
  Eltmo answers its queries.

### Choose who sees a report

Without any setup, everyone who can open Reports sees every report. **Share**, on a report or folder, limits it to teams
and people. What is inside a folder follows the folder unless it has its own setting. There are two ways to change it:

- **In Development**, by developers: the choice goes to `reports/access.yaml` on your branch and applies in Staging and
  Production once the pull request is merged there.
- **In any other environment**, by its admins: the choice counts there at once, without a pull request. It is kept in
  Eltmo's database, written to the audit log, and stands in for what the file says about that report or folder, in that
  environment only. **Go back to the version in git** undoes it.

**More > Who sees what** lists every folder and report with who sees it and which setting decides, and shows what one
person or team would find under **View as a person or team**.

The file has the form of [Evidence's access file](https://docs.evidence.dev/features/page-level-access-control); Evidence
only applies it in its paid Studio, so here Eltmo applies it, to its own users and teams:

```yaml
project:
  grants: {viewers: [$org]}            # everyone who can open Reports
folders:
  finance:                             # every report under pages/finance/
    inherit: false                     # only these people, not the ones above
    grants: {viewers: [finance-team]}
pages:
  finance/board:
    grants: {viewers: [ceo@example.com]}   # these people as well
```

- A name without `@` is a **team**, in lower case with dashes ("Finance team" is `finance-team`). A team that follows an
  SSO group changes with the group. A name with `@` is the email address of one user.
- `project` is required. `$org` means everyone and only works there. `viewers: []` means developers and admins only.
- Lists add up from the project to the folder to the page. `inherit: false` drops what is above it. A page or folder is
  written in lower case, without `.md`.
- Both only narrow. Someone who may not open Production does not get in by being named here.
- **Developers and admins see every report**, because they can read the files. Everyone else does not see a hidden
  report in the list, by its address, or in the files, search and Git pages of Eltmo.
- Each environment uses the file in its own branch, together with what its admins set there.
- If the file has a mistake, only developers and admins see reports until it is fixed, and the page tells them what is wrong.
- This hides **reports, not data**. The tables behind a report still follow roles and masking: a person who may use the
  SQL page can query them there. Mark columns as sensitive in Governance to protect the values.
- Renaming a team changes its name in the file too: update the file, or the team loses access.

## Reports in lineage

Lineage shows each report after the models and metrics it reads, for the branch or environment you are viewing. It is
read from the report files, so there is nothing to sync. **Show in lineage** under a report goes there.

- Trace a column in Lineage to see which reports use it, also when they use it through a metric.
- A pull request check lists the reports that read what changed. It says a report would break when a model, metric or
  documented column it uses is removed.
- Reports also count as readers in data contracts, data products and deprecations.
- People see only the reports they may open.

Column use is found by name in the charts and queries of the report. `select *` shows the model, not its columns.

## How fresh the numbers are

A chart's answer is kept for 5 minutes, so opening a report again or going back to it does not ask the warehouse again.
A new dbt build ends that at once. **Refresh** (or **More > Refresh the data**) asks the warehouse again. Masking is
applied for each person, also to kept answers, and every question is in the audit log, with `kept` when the warehouse was
not asked.

## Maps and your own code

Maps, custom charts, HTML blocks and embedded pages need more from the browser than other blocks:

- **Maps** load the map program from `cdn.jsdelivr.net`, the background from `tiles.openfreemap.org` and the outlines of
  countries and states from `geo.evidence.work`. Those sites see the address of each viewer's computer and the area
  shown. They do not get your data.
- **HTML, custom charts and custom maps** run JavaScript that a developer wrote, in a closed-off frame. It cannot reach
  Eltmo or the viewer's sign-in, but it can read the report's data and load from, or send to, other sites. Review such a
  block like any other code in the pull request.

Set `ELTMO_REPORTS_OUTSIDE=off` to allow none of this. The report list then marks pages that use it, and those blocks do
not show.

## Limits

- A chart whose query returns more than `ELTMO_SQL_MAX_ROWS` rows (10,000) shows an error instead of partial numbers.
- A `custom_sql` date setting in `evidence.config.yaml` does not work, because Evidence would run it itself.
- Evidence's paid Studio features (editing together, agents, scheduled emails, comments, embedding) are not included.

## Running it

The Docker image includes a pinned Evidence program (about 120 MB). Each environment whose reports are open uses one
process of about 200 MB of memory, which stops after an hour without use.

| Setting | Default | What it does |
| --- | --- | --- |
| `ELTMO_REPORTS` | `on` | `off` turns Reports off |
| `ELTMO_REPORTS_OUTSIDE` | `on` | `off` turns off maps, custom code and embedded pages in reports |
| `ELTMO_REPORTS_MAX` | `4` | Most report processes at once; the least recently used one stops first |
| `ELTMO_REPORTS_CACHE_SECONDS` | `300` | How long a chart's answer is kept; `0` asks the warehouse every time |
| `ELTMO_EVIDENCE_BIN` | `evidence` | Path of the program, for installs without the image |

Without the image, copy `/usr/local/bin/evidence` out of the `evidencedev/serve` image of the version in the `Dockerfile`. To
upgrade, change the version and digest in the `Dockerfile` and run `backend/tests/test_reports.py` with the new program on the `PATH`. Then
write the list of blocks for the builder again with `scripts/evidence-catalog/export.ts`; its first lines say how.
