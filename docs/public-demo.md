# A public demo

A server that anyone may open to look around, with sample data and no account. Use it to show Eltmo to people
who have nothing installed yet. It is a server of its own: never turn an install with real projects into one.

## What a visitor can do

**Look around** on the first page gives each visitor an account of their own with the viewer role, for four hours. They can
open the catalog, lineage, runs, tests, data quality, contracts, data products and the glossary of the retail sample, query it
on the SQL page and make charts in Explore. They see six days of runs, one of which failed.

Everything else is refused: changing files or settings, running dbt, loading data, reports, Git, tokens. Building needs the
developer role, and [a developer can run code on the server](security-review.md), so people who want to build should
[start their own](install.md).

## How it stays safe

- **Nothing real is in it.** With `ELTMO_PUBLIC_DEMO=on` every other `ELTMO_` setting is ignored, except the public address, the
  commit and the CSP mode. Other variables, such as a database address or a cloud key, are removed from the process at start. There is no
  admin, no password and no way to sign in.
- **Visitors get a list of what is open** (`READS` and `WRITES` in `backend/app/publicdemo.py`). A route that is not on it is
  refused, and a test fails until somebody decides about a new one.
- **A query runs in a process of its own**, without environment variables, files or network. It ends after 10 seconds, holds at most 400 MB of
  memory and returns at most 1,000 rows or 2 MB. Three run at once; each visitor may ask 20 a minute.
- **One address can open 30 visits an hour**, and at most 2,000 visitors are kept.
- **Every start is a fresh start.** The data folder is wiped and filled again, and the history is moved so that the last run is recent.

## How it stays cheap

- **The app runs only while somebody uses it.** A small program (`backend/app/demodoor.py`, about 20 MB) answers the address and shows the first page.
  **Look around** starts the app, which takes about five seconds, and it stops ten minutes after the last visitor did something. Search engines
  and scanners see only the first page.
- **A monthly budget.** `ELTMO_PUBLIC_DEMO_BUDGET=1.5` adds up memory, processor time and traffic at Railway's prices of December 2026. At that
  amount the app stops and the page says that the demo is closed until next month. Twenty cents later the page stops too, until you redeploy.
  The sum is kept in `/data`, which has to be a volume; without one the demo stays closed.

The budget is Eltmo's own estimate and not the platform's bill. Leave some room below what you want to spend, and compare the two after the first days.
Somebody who wants to can use the budget up in about two days and close the demo for the rest of the month.

## Make one

The sample history is made while the image is built, which adds about three minutes:

```sh
docker build --build-arg ELTMO_PUBLIC_DEMO=on -t eltmo-demo .
docker run -p 8000:8000 -e ELTMO_PUBLIC_DEMO=on --memory 1g --cpus 1 \
  -e ELTMO_PUBLIC_DEMO_BUDGET=1.5 -v eltmo-demo:/data eltmo-demo
```

It needs no database, and a volume only for the budget. An image built without the build argument refuses to start as a demo.

### On Railway

1. Create a **new project**, so the demo shares no private network and no variables with anything else, and add a service from the repository.
2. Add these variables. Railway passes the first one to the build as well.

   | Variable | Value |
   | --- | --- |
   | `ELTMO_PUBLIC_DEMO` | `on` |
   | `ELTMO_PUBLIC_URL` | `https://${{RAILWAY_PUBLIC_DOMAIN}}` |
   | `PORT` | `8000` |
   | `ELTMO_PUBLIC_DEMO_BUDGET` | `1.5`, in dollars a month |
   | `ELTMO_PUBLIC_DEMO_BUDGET_DAY` | the day your Railway billing month begins |

3. In the service's settings, set the health check path to `/api/ready`, one replica, and the limits to 1 GB of memory and 1 vCPU.
4. Add a volume at `/data`. It holds one small file.
5. Turn on **Serverless**, so that even the small program sleeps after 5 to 10 quiet minutes. The first visitor after that may have to reload once.
6. Set the restart policy to **On failure**, so that a demo that ended itself stays off.
7. Generate a domain. Add no database.

Railway's own usage limit is for the whole workspace: reaching it stops your other services too.

A new deploy, or a restart, resets the demo.

## Settings

| Setting | What it does |
| --- | --- |
| `ELTMO_PUBLIC_DEMO` | `on` makes this server a public demo. Unset: nothing on this page applies. |
| `ELTMO_PUBLIC_DEMO_BUDGET` | Dollars a month after which the demo closes. Unset: no limit. |
| `ELTMO_PUBLIC_DEMO_BUDGET_DAY` | The day of the month the sum starts again (1 to 28, `1` when unset). |
| `ELTMO_PUBLIC_DEMO_DIR` | The scratch folder, wiped at every start (`/tmp/eltmo-public-demo`). Must be the same while building and running. A folder that holds anything but a demo is refused. |
| `ELTMO_PUBLIC_DEMO_SNAPSHOT` | Where the prepared sample is (`demo-snapshot/data` in the repository). |

Without Docker: `cd backend && python -m app.publicdemo build`, then `ELTMO_PUBLIC_DEMO=on python -I app/demodoor.py`.
