# Release notes, sprint releases and roll back

Every time new code reaches **Staging** or **Production** (a pull request merged into the environment's
branch, noticed by deploy on merge within about a minute), Eltmo writes a **release**. Open
**Run → Releases** to read them as a list or a calendar.

## What a release says

- **Changes**, grouped as *Breaking or removing*, *New*, *Fixes* and *Other changes*. One line per pull
  request: title, number and author. When a promotion pull request (Staging to Production) went out, the
  list is the changes it carried, not "Promote Staging to Production".
- **What changed in the project:** models, seeds, snapshots, macros, tests, dlt pipelines, jobs, model
  properties (YAML), packages and `dbt_project.yml`, each as added, changed or removed.
- A **heads-up** when models were removed: they stay in the warehouse, but whatever still reads them breaks.

The notes come from git alone (the first-parent history between the old and new commit, and the commit
list a promotion pull request carries), so they work with a deploy key and no GitHub API access. Where
Eltmo can reach the GitHub API, pull requests also add their labels (`bug`, `breaking`, `feature`),
real title and author. Titles starting with *add / new / feat* go under New, *fix* under Fixes, and
*remove / drop / breaking* under Breaking or removing.

## Editing

**Edit notes** changes the title and the markdown; the release shows "edited by". **Write again from
commits** throws the edits away and regenerates. Developers and admins can do both.

## Sprint releases

A team that deploys often gets many small releases. **Releases → Sprints → New sprint release** joins everything that
reached Production (or another environment) between two days into one set of notes:

- Name it, pick the first and last day (UTC) and untick any change you want to leave out. The next one suggests the
  next number and the days that follow.
- The draft lists what is new, new models with the first sentence of their description, new metrics and metrics that are
  calculated differently, fixes, what is deprecated and when it goes, what was removed, and what was rolled back.
- **Edit notes** to put it in your own words. Until you do, releases that arrive in the period are added by themselves.
  After an edit your text is left alone, and the page says how many newer releases it does not mention. **Dates and
  changes** writes the draft again.
- **Share** posts the notes to the Slack, Teams, email or webhook channels you tick (never to PagerDuty or Opsgenie).
  **Download** gives a markdown file.
- **Still in Staging** below the notes shows what has not gone out yet, as of now. It is not part of the notes.

A sprint release describes what already went out. It does not hold changes back or send them out together; that is what
[Deploy](deploying.md) is for.

## Roll back

**Roll back** on a release opens a pull request that undoes it. Nothing changes until that pull request is merged, and
the usual review and checks apply. You choose:

- **Only this release.** Later releases stay. Not possible when a later one changed the same lines; the dialog names it.
- **This release and everything after it.** The code goes back to how it was just before the release.
- **Undo it in Staging too** (ticked by default): a second pull request takes the change out of the environments below
  that still have it.

**The code goes back, the data does not.** Tables keep today's rows until a job builds them again, incremental models
keep rows already written until a full refresh, models the release added stay in the warehouse until someone drops them,
and loaded rows and snapshot history stay. The dialog and the pull request list this for the files at hand.

**It does not come back by accident.** While Staging still has a change that was rolled back from Production, the
Production lane on Deploy says so, and promoting it or merging a pull request that would return it asks first. Say
**Send it again** when it has been fixed. A merge made on GitHub itself does not ask, so undoing it in Staging too is the
safe choice.

To bring a rolled back change in again as it was, roll back the release that rolled it back.

## The calendar

The **Calendar** view shows each release as a chip on its day (orange for Staging, red for Production, with
the number of changes). Click a chip to read it below the month. Times are UTC.

## The changelog and announcements

- **Changelog** downloads every release, newest first, as one `changelog.md`.
- Add a Slack, Teams, email or webhook channel under **Alerts and SLAs** and tick **New release notes are
  published** to announce each release (title, the notes, a link).

## Earlier history

Releases are written from the moment this feature is on. On an environment with no releases yet, **Write
notes for recent history** writes one release for each of the last ten commits of the branch (no
announcements are sent for those).

## Access

You see releases of the environments you may see (a Consumer sees only the environments they were given).
Editing notes, writing a sprint release and proposing a roll back take the developer role in that environment; who may merge
the pull request is set per environment as always. The page can be hidden per role and environment under Access → Pages in the menu.
