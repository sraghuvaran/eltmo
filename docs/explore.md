# Explore

Explore (Discover > Explore, formerly the Metrics page) answers questions from the metrics your team defined in dbt,
without SQL. You put fields on shelves; MetricFlow writes the query from your semantic models.

## Putting a question together

| Shelf | What goes there |
|---|---|
| **Values** | Metrics: the numbers to show |
| **Rows** | A line for each value of a field, or for each day, week, month, quarter or year |
| **Columns** | The same, side by side: a pivot table |
| **Filters** | Show only some: by values, by period, or by the size of a metric |

- **Drag** a field to a shelf, or **click** it to add it (metrics to Values, everything else to Rows). Click it again to
  take it out. On a phone, tap **Add fields**; hold a field on a shelf for a moment to drag it.
- **Click a field on a shelf** to sort by it, change a date from months to weeks, move it, filter by it or remove it.
- Fields that the semantic model does not connect to what you have turn grey, and say why when you click them.
- **Click a value in the table** to look at only that. A month opens into its days.
- **Search fields** stays at the top of the list and looks inside folded groups too. Click a group's name to fold it, or
  **Collapse all**; the button beside the search hides the whole list. Eltmo remembers this in your browser.
- **Back** in the browser undoes a step. The address holds the whole question, so copying it shares what you see.

The chart follows the table: the first field runs along the axis and the others split it into colors. It shows at most
8 colors, the biggest ones; the table has them all. Metrics of a very different size or kind get a chart each instead of
two scales on one. Averages and ratios are never stacked, because their parts do not add up.

## The numbers

- Totals are separate questions to MetricFlow, never sums of the rows shown. The total of an average order value is the
  average over all orders, and a customer who bought in two channels counts once in the total.
- "In the last 3 months" counts the current month and moves along with the date. The exact days are under the table.
- When there are more dates than rows allowed, the latest ones show.
- "Is not" keeps rows that have no value.
- Totals switch off while a metric is filtered, because they would count the rows that the filter hides.

The page follows the environment picker, like the Catalog. Queries are read-only, use the limits of the
[SQL page](sql.md) (`ELTMO_SQL_TIMEOUT`, `ELTMO_SQL_MAX_ROWS`), are written to the audit log, and hide sensitive columns from people
who may not see them.

Turn off **Update while I change things** under the table to ask only when you press Update, for a warehouse that
charges per query.

## Keeping and sharing

- **Save** gives the question a name that everyone in the project can open. Only its author or an admin can change or
  delete it. Consumers can explore and share links, but not save.
- **Open saved** also lists the saved queries defined in dbt. One whose filter Explore cannot show says so.
- **Add to report** (developers, in Development) puts the chart or table in a [report](reports.md), which asks for the
  numbers itself. It changes the report's file on your branch, so it reaches Production through Deploy.
- **From a report**: **Add chart** in Edit report opens this page for that report, and **Add to report** takes you back
  with the chart in place. Clicking a chart, table or number of metrics in the report opens it here again, with its
  filters. What you set by hand stays: size, colors, reference lines, which viewer filters it follows. A chart that
  does something Explore cannot show (a second axis, a condition written as SQL) opens in its form instead.
- **Download CSV** saves the table, and **Use elsewhere** gives a web address for Excel, Power BI or a script (see the
  [Semantic Layer API](semantic-layer.md)).
