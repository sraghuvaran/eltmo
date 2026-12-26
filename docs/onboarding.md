# Setup guide and in-app help

## Setup guide

For the whole path from install to Production, read [getting-started.md](getting-started.md).

A new install opens the setup guide (`/welcome`) by itself for admins. It walks through:

1. **Welcome**: shows whether dbt Core is installed on the server, and offers a **sample project**
   (the retail demo on DuckDB, built in the background) if you want to look around first.
2. **GitHub**: save a personal access token (checked with GitHub, then stored encrypted) and the commit
   name and email. With GitHub sign-in configured, each person can also connect their own account.
3. **Project**: add a project from a git URL (branches are loaded, which also checks access) or a server folder.
4. **Warehouse**: create and test connections (PostgreSQL, DuckDB, Redshift, BigQuery), one per environment.
5. **Environments**: Production (required), plus Staging or any other steps you want between Development and
   Production, each with its own branch and connection. Development is created for you.
6. **Done**: links to the IDE, jobs, catalog, access and alerts.

Every step can be skipped. Reopen the guide any time from **Setup guide** in the menu under your picture (top right). The Projects page shows
a "Continue setup" banner while a project lacks a connection or environments. **Skip the guide** or **Finish**
stops the guide from opening by itself.

The guide uses the same API as the Projects, Connections and Environments pages, so nothing it does is special.
Extra endpoints: `GET /api/onboarding` (what is set up), and admin-only `POST /api/onboarding/dismiss`,
`/github/check` and `/sample`.

## Help

* **Help** in the same menu, or the `?` key, opens a panel for the current page: what it is for, tips, and links to docs.
* Each page shows a one-time tip at the top. Dismiss it, or tick **Hide page tips** in the help panel. Both are
  remembered per browser.
* Doc links point to the `docs/` folder of the repository on GitHub. Add a page's text in
  `frontend/src/components/help.tsx` (`TOPICS`).
