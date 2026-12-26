# Jobs that run when new data arrives

A schedule guesses when the data will be ready. A data trigger starts the job when it is.
Open a job, then **When it runs → Run when new data arrives → Add a data trigger**.

| Trigger | Fires when |
| --- | --- |
| **A dlt pipeline loads rows** | the pipeline finishes a successful load that brought at least one row. The load can come from a job, the Ingestion page or Develop. A load that reports no rows is not news. |
| **A dbt source gets new rows** | the newest row of the source is newer than last time. Eltmo reads `MAX(loaded_at_field)` of the source (the same field `dbt source freshness` uses). A source without one is watched by its row count. |

How it behaves:

- **One look a minute.** The scheduler looks at each trigger about once a minute, in the job's own environment and on its own connection (Staging reads Staging's database).
- **Turning it on never fires by itself.** The first look only remembers where the data is, like deploy on merge.
- **A burst starts one run.** After a data-started run the job waits *Wait at least N minutes* (default 5; 0 turns the wait off). Data that arrives meanwhile is picked up by the next run, because the trigger's mark moves only when a run starts.
- **Nothing is lost while the job runs.** If the job is still running, or the wait is not over, the trigger waits.
- **Schedules and other triggers keep working.** A job can have a cron schedule, "run after" jobs, "when the branch changes" and data triggers together. The run page shows `data` as the trigger and says which source or pipeline fired it.
- **Pause with Enabled.** An unchecked job never looks.

In a Staging or Production job file:

```yaml
data_triggers:
  - {kind: dlt, pipeline: pokeapi}
  - {kind: source, source: raw.orders}   # source_name.table_name
min_gap_minutes: 10
```

Notes: a source is found in the environment's last manifest, so run `dbt parse` or a build in that environment once. A `loaded_at_field` must be a plain column. Only one Eltmo replica (the scheduler) looks, so multi-replica installs do not fire twice.
