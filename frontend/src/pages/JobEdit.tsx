import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useOutletContext, useParams, useSearchParams } from 'react-router-dom'
import { api, getEnv, setEnv, type DataTrigger, type Environment, type Project, type IngestOverview, type Job, type JobStep } from '../api'
import Icon from '../components/Icon'
import { roleAtLeast, useSession } from '../components/auth'
import { Empty, ErrorBox, useApi, Pending } from '../components/common'
import { CRON_PRESETS, describeCron } from '../components/jobs'
import Combobox, { type ComboOption } from '../components/Combobox'
import type { CompletionData } from '../components/dbtComplete'
import EnvVarsEditor from '../components/EnvVarsEditor'
import { ActionBar } from '../components/ui'
import { usePickLists } from '../components/pickLists'

const COMMANDS = ['dlt', 'build', 'run', 'test', 'seed', 'snapshot', 'deps', 'source freshness', 'docs generate', 'compile', 'parse']
const TIMEZONES = (() => {
  try {
    return ['UTC', ...(Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf('timeZone').filter((z) => z !== 'UTC')]
  } catch {
    return ['UTC']
  }
})()

type Form = Omit<Job, 'id' | 'project_id' | 'next_run_at' | 'created_by' | 'running_job_run_id' | 'last_run' | 'runs'>

const EMPTY: Form = {
  name: '', description: '', steps: [{ command: 'build' }], target: '', environment_id: null, schedule: '0 6 * * *',
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC', depends_on: [], retries: 0, retry_delay: 60,
  timeout_minutes: null, notify_url: '', notify_on: 'failure', enabled: true, pull_first: true, deps_first: false, profile_after: false, alert_channel_ids: [], env_vars: [], data_triggers: [], min_gap_minutes: 5, publish_mode: 'direct',
}

export default function JobEdit() {
  const { projectId, jobId } = useParams()
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const { can } = useSession()
  const { data: existing, error: loadError } = useApi<Job>(jobId ? `/api/jobs/${jobId}` : null)
  const { data: all } = useApi<Job[]>('/api/jobs')
  // "Send to Staging" on a Development job: this form for the next environment, filled in from that job
  const fromId = jobId ? null : params.get('from')
  const toEnv = fromId ? params.get('env') : null
  const { data: source, error: sourceError } = useApi<Job>(fromId ? `/api/jobs/${fromId}` : null)
  const { data: envs } = useApi<Environment[]>(`/api/projects/${projectId}/environments`)
  const picks = usePickLists(projectId)
  const { data: alertInfo } = useApi<{ channels: { id: number; name: string; kind: string }[] }>(`/api/projects/${projectId}/alerts`)
  const { project } = useOutletContext<{ project?: Project }>() ?? {}
  // developers work in the development environment; staging, production and the shared checkout are for admins
  const roleIn = (id: number) => project?.my_roles?.environments[String(id)] ?? project?.my_roles?.project
  // staging and production jobs are files: saving one opens a pull request, which a developer may do (merging is up to the environment's rule)
  const deployEnvs = (envs ?? []).filter((e) => roleAtLeast(roleIn(e.id) ?? (can('admin') ? 'admin' : 'viewer'), e.kind === 'development' || e.jobs_from_files ? 'developer' : 'admin'))
  const adminHere = project?.my_roles ? roleAtLeast(project.my_roles.project, 'admin') : can('admin')
  const [form, setForm] = useState<Form>(EMPTY)
  const { data: ingest } = useApi<IngestOverview>(`/api/projects/${projectId}/ingest${form.environment_id ? `?environment_id=${form.environment_id}` : ''}`)
  const pipelines = ingest?.pipelines ?? []
  const depLabel = (j: Job) => `${j.project_name && String(j.project_id) !== projectId ? `${j.project_name} / ` : ''}${j.name}`
  const { data: completion } = useApi<CompletionData>(`/api/projects/${projectId}/ide/completions`, [getEnv(projectId)])
  const nodeOptions: ComboOption[] = useMemo(() => (completion?.models ?? []).map((m) => ({ value: m.name, label: m.name, hint: m.type })), [completion])
  const [target, setTarget] = useState<Job | null>(null)  // the job of the same name already there, which sending updates
  const [filled, setFilled] = useState(false)
  const [notCarried, setNotCarried] = useState<string[]>([])
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [proposed, setProposed] = useState<{ url?: string; compare_url?: string; number?: number; environment: string; branch: string; file: string; message?: string; removal?: boolean } | null>(null)

  useEffect(() => {
    if (existing) setForm({ ...EMPTY, ...existing, env_vars: existing.env_vars ?? [], description: existing.description ?? '', target: existing.target ?? '', notify_url: existing.notify_url ?? '' })
  }, [existing])

  useEffect(() => {  // the pickers in the form suggest what the environment being sent to has
    if (toEnv && getEnv(projectId) !== toEnv) setEnv(projectId!, toEnv, { auto: true })
  }, [projectId, toEnv])

  useEffect(() => {
    if (!source || !toEnv || !all || filled) return
    const there = all.filter((j) => j.project_id === source.project_id && j.kind !== 'deploy' && (j.environment_ids ?? []).includes(Number(toEnv)))
    const match = there.find((j) => j.name === source.name) ?? null
    // jobs it runs after are the ones with the same name over there; a job of another project stays as it is
    const missing: string[] = []
    const depends_on = source.depends_on.flatMap((id) => {
      const dep = all.find((j) => j.id === id)
      if (dep && dep.project_id !== source.project_id) return [id]
      const same = dep && there.find((j) => j.name === dep.name)
      if (!same) missing.push(dep?.name ?? `job #${id}`)
      return same ? [same.id] : []
    })
    // variables and the webhook can hold secrets and differ per environment: they are set there, not copied
    setForm({ ...EMPTY, ...source, description: source.description ?? '', target: '', depends_on, environment_id: Number(toEnv), environment_ids: [Number(toEnv)],
      env_vars: match?.env_vars ?? [], notify_url: match?.notify_url ?? '' })
    setTarget(match)
    setNotCarried([
      ...missing.map((n) => `It runs after "${n}", which is not there yet. Send that job first, or pick another one below.`),
      ...(source.env_vars?.length ? [`Its variables (${source.env_vars.map((v) => v.name).join(', ')}) are not copied, because their values can differ per environment.`] : []),
      ...(source.notify_url ? ['Its alert webhook is not copied.'] : []),
      ...(source.enabled ? [] : ['It is paused in Development, so it would be paused there too. Tick Enabled below if it should run.']),
    ])
    setFilled(true)
  }, [source, all, toEnv, filled])

  useEffect(() => {  // without the right to use the shared checkout, start in the first environment they can use
    if (jobId || fromId || form.environment_id != null || !deployEnvs.length) return
    // start in the environment picked in the top bar (e.g. Staging), when this user can deploy it
    const asked = params.get('env')  // "Add a job" from an environment's lane on the Deploy page
    const picked = asked ?? getEnv(projectId)
    const current = deployEnvs.find((e) => String(e.id) === picked || (picked === 'dev' && e.kind === 'development'))
    if (current) setForm((f) => ({ ...f, environment_id: current.id, environment_ids: [current.id] }))
    else {  // nothing picked, or an environment this user cannot add jobs to: start in Development, else the first they can use
      const fallback = deployEnvs.find((e) => e.kind === 'development') ?? deployEnvs[0]
      setForm((f) => ({ ...f, environment_id: fallback.id, environment_ids: [fallback.id] }))
    }
  }, [jobId, adminHere, deployEnvs.length]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!can('developer')) return <Empty>Only developers and admins can create or change jobs.</Empty>

  const set = <K extends keyof Form>(k: K, v: Form[K]) => setForm({ ...form, [k]: v })
  const setStep = (i: number, patch: Partial<JobStep>) => set('steps', form.steps.map((s, j) => (j === i ? { ...s, ...patch } : s)))
  const editId = jobId ?? (target ? String(target.id) : undefined)
  const others = (all ?? []).filter((j) => String(j.id) !== editId)
  const cronIsPreset = CRON_PRESETS.some(([c]) => c === (form.schedule ?? ''))
  const envIds = form.environment_ids?.length ? form.environment_ids : form.environment_id ? [form.environment_id] : []
  const selectedEnv = (envs ?? []).find((e) => e.id === envIds[0])
  const asFile = !!selectedEnv?.jobs_from_files
  // models and pipelines the job names that the environment being sent to does not have (as of its last build)
  const modelNames = new Set((completion?.models ?? []).map((m) => m.name))
  const notThere = !filled ? [] : [...new Set(form.steps.flatMap((s) => s.command === 'dlt'
    ? (ingest && s.pipeline && !pipelines.some((p) => p.name === s.pipeline) ? [s.pipeline] : [])
    : (modelNames.size ? `${s.select ?? ''} ${s.exclude ?? ''}`.split(/[\s,]+/) : []).map((w) => w.replace(/^(@|\d*\+)/, '').replace(/\+\d*$/, '')).filter((w) => /^\w+$/.test(w) && !modelNames.has(w))))]

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const body = { ...form, environment_ids: envIds, environment_id: envIds[0] ?? null, env_vars: form.env_vars.filter((v) => v.name.trim()), schedule: form.schedule || null, target: envIds.length ? null : form.target || null, notify_url: form.notify_url || null }
      if (asFile) {  // Staging and Production: the job is a file, so this opens a pull request
        setProposed(await api.post(`/api/projects/${projectId}/jobs/propose${editId ? `?job_id=${editId}` : ''}`, body))
        return
      }
      if (editId) await api.put(`/api/jobs/${editId}`, body)
      else await api.post(`/api/projects/${projectId}/jobs`, body)
      navigate(`/p/${projectId}/jobs`)
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    if (!jobId) return
    const viaPr = asFile && existing?.source === 'repo'  // the job's file goes, through a pull request
    if (!window.confirm(viaPr ? `Open a pull request that removes the job "${form.name}"? It keeps running until that is merged.` : `Delete the job "${form.name}" and its run history?`)) return
    setError(null)
    try {
      if (viaPr) { setProposed({ ...(await api.post<NonNullable<typeof proposed>>(`/api/jobs/${jobId}/propose-removal`)), removal: true }); return }
      await api.del(`/api/jobs/${jobId}`)
      navigate(`/p/${projectId}/jobs`)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (jobId && !existing) return <Pending error={loadError} />
  if (fromId && !filled) return <Pending error={sourceError} />
  return (
    <>
      <div className="page-head">
        <div><h1>{jobId ? `Edit ${existing?.name ?? 'job'}` : fromId ? `Send ${source?.name} to ${selectedEnv?.name ?? '…'}` : 'New job'}</h1><div className="sub">What runs in an environment: dlt loads and dbt commands, on a schedule, after a merge, or by hand. Each run uses the latest code on the environment's branch.</div></div>
        <ActionBar>
          {jobId && <button className="ghost danger" onClick={remove}>Delete</button>}
          <button onClick={() => navigate(`/p/${projectId}/jobs`)}>Cancel</button>
          <button className="primary" disabled={busy || !form.name.trim()} onClick={save}>{asFile ? 'Open pull request' : editId ? 'Save' : 'Create job'}</button>
        </ActionBar>
      </div>
      <ErrorBox error={error} />
      {proposed && (
        <div className="panel" style={{ marginBottom: 12 }}>
          <h2>{proposed.url ? `Pull request #${proposed.number} opened` : 'Branch pushed: finish the pull request on GitHub'}</h2>
          <p>
            {proposed.removal
              ? <>It removes <span className="mono">{proposed.file}</span> from <span className="mono">{proposed.branch}</span>. The job stops running in {proposed.environment} when the pull request is merged.</>
              : <>The job's file <span className="mono">{proposed.file}</span> is on a new branch off <span className="mono">{proposed.branch}</span>. It goes live in {proposed.environment} when the pull request is merged.</>}
          </p>
          <div className="row">
            {(proposed.url || proposed.compare_url) && <a className="button primary" href={proposed.url || proposed.compare_url} target="_blank" rel="noreferrer">{proposed.url ? 'Open the pull request' : 'Open GitHub to create it'}</a>}
            <button onClick={() => navigate(`/p/${projectId}/jobs`)}>Back to jobs</button>
          </div>
        </div>
      )}
      {fromId && !proposed && (
        <div className="notice" style={{ marginBottom: 12 }} data-testid="sent-from">
          {target ? <>{selectedEnv?.name} already has a job with this name, so this changes it.</> : <>Filled in from the Development job. Change what should be different in {selectedEnv?.name}, such as the schedule.</>}
          {(notCarried.length > 0 || notThere.length > 0) && (
            <ul style={{ margin: '6px 0 0', paddingLeft: 18 }}>
              {notThere.length > 0 && <li><b>Not in {selectedEnv?.name} as of its last build: <span className="mono">{notThere.join(', ')}</span>.</b> Send that code from <Link to={`/p/${projectId}/deploy`}>Deploy</Link> first, or the job has nothing to run.</li>}
              {notCarried.map((t) => <li key={t}>{t}</li>)}
            </ul>
          )}
        </div>
      )}
      <div className="grid" style={{ gridTemplateColumns: 'minmax(0, 3fr) minmax(0, 2fr)' }}>
        <div className="panel">
          <h2>What it runs</h2>
          <div className="field"><label>Name</label><input value={form.name} onChange={(e) => set('name', e.target.value)} placeholder="Nightly build" /></div>
          <div className="field"><label>Description</label><input value={form.description ?? ''} onChange={(e) => set('description', e.target.value)} placeholder="Optional" /></div>
          <div className="field steps-edit">
            <label>Steps, in order</label>
            <div className="step-row step-heads hint"><span>Command</span><span>Select</span><span>Exclude</span><span title="--full-refresh">Full refresh</span><span /></div>
            {form.steps.map((s, i) => (
              <div key={i} style={{ display: 'contents' }}>
              <div className="step-row">
                <Combobox ariaLabel="Command" value={s.command} options={COMMANDS.map((c) => ({ value: c, label: c === 'dlt' ? 'dlt pipeline (load)' : c }))}
                  onChange={(v) => setStep(i, v === 'dlt' ? { command: 'dlt', pipeline: s.pipeline || pipelines[0]?.name || '' } : { command: v })} />
                {s.command === 'dlt' ? (
                  <Combobox className="step-wide" ariaLabel="Pipeline" placeholder="Pick a pipeline…" value={s.pipeline ?? ''} onChange={(v) => setStep(i, { pipeline: v })}
                    options={[...pipelines.map((p) => ({ value: p.name, label: p.name, hint: `${p.source}${p.dataset ? ` → ${p.dataset}` : ''}` })),
                      ...(s.pipeline && !pipelines.some((p) => p.name === s.pipeline) ? [{ value: s.pipeline, label: s.pipeline, hint: 'not in this checkout' }] : [])]} />
                ) : (
                  <>
                    <div className="step-field" data-label="Select"><Combobox freeText ariaLabel="Select" options={nodeOptions} placeholder="e.g. tag:daily +fct_orders" value={s.select ?? ''} onChange={(v) => setStep(i, { select: v })} /></div>
                    <div className="step-field" data-label="Exclude"><Combobox freeText ariaLabel="Exclude" options={nodeOptions} placeholder="optional" value={s.exclude ?? ''} onChange={(v) => setStep(i, { exclude: v })} /></div>
                    <div className="step-field check" data-label="Full refresh"><input type="checkbox" aria-label="Full refresh" style={{ width: 'auto' }} checked={!!s.full_refresh} onChange={(e) => setStep(i, { full_refresh: e.target.checked })} /></div>
                  </>
                )}
                <button className="ghost step-remove" title="Remove step" disabled={form.steps.length === 1} onClick={() => set('steps', form.steps.filter((_, j) => j !== i))}><Icon name="x" size={14} /></button>
              </div>
              <div className="hint" style={{ display: 'flex', gap: 14, flexWrap: 'wrap', alignItems: 'center', margin: '-2px 0 6px' }}>
                <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>If this step fails
                  <Combobox style={{ width: 170, flex: 'none' }} ariaLabel="If this step fails" value={s.on_failure ?? 'stop'} onChange={(v) => setStep(i, { on_failure: v as 'stop' | 'continue' })}
                    options={[{ value: 'stop', label: 'stop the job' }, { value: 'continue', label: 'keep going' }]} />
                </label>
                {['build', 'run', 'test', 'seed', 'snapshot'].includes(s.command) && envIds.length > 0 && (
                  <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                    <input type="checkbox" style={{ width: 'auto' }} checked={!!s.changed_only} onChange={(e) => setStep(i, { changed_only: e.target.checked })} />
                    Only what changed since the last successful run here
                  </label>
                )}
                {s.command === 'dlt' && i > 0 && form.steps[i - 1].command === 'dlt' && (
                  <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                    <input type="checkbox" style={{ width: 'auto' }} checked={!!s.parallel} onChange={(e) => setStep(i, { parallel: e.target.checked })} />
                    Run at the same time as the step above
                  </label>
                )}
              </div>
              {s.command !== 'dlt' && (
                <input className="mono" style={{ margin: '-2px 0 6px' }} value={s.vars ?? ''} aria-label="dbt vars for this step" placeholder="dbt vars for this step (YAML), e.g. {start_date: '2024-01-01'}; overrides the environment's" onChange={(e) => setStep(i, { vars: e.target.value })} />
              )}
              </div>
            ))}
            <button className="ghost" onClick={() => set('steps', [...form.steps, { command: form.steps.some((x) => x.command === 'build') ? 'test' : 'build' }])}><Icon name="plus" size={14} /> Add step</button>
            <div className="hint">If a step fails, later steps don't run, unless you set it to keep going (the job then finishes as success with a note). Back-to-back dlt steps can run at the same time. Common pattern: <code>dlt pipeline</code> (load raw data) → <code>deps</code> → <code>build</code> → <code>source freshness</code>. Pipelines load into the job's environment's database.</div>
          </div>
          {(envs ?? []).length > 0 && (
            <div className="field">
              <label>Runs in</label>
              <div className="row chk">
                {selectedEnv ? (
                  <>
                    <span className={'badge kind-badge ' + selectedEnv.kind}>{selectedEnv.name}</span>
                    <span className="hint">{selectedEnv.branch ? `branch ${selectedEnv.branch}` : "the project's main branch, not your workspace"} · connection {selectedEnv.target ?? 'default'}</span>
                  </>
                ) : <span className="hint">No environment: the project's main checkout (older job)</span>}
              </div>
              <div className="hint">
                {jobId ? 'A job stays in its environment.' : fromId ? 'The Development job stays as it is.' : 'A new job belongs to the environment picked in the top bar. To create one elsewhere, switch the picker first.'}
                {!jobId && !selectedEnv && !adminHere && ' Developers can schedule jobs in development; an admin has to add jobs for the other environments.'}
              </div>
              {asFile && (
                <div className="notice" style={{ marginTop: 8 }}>
                  {selectedEnv?.name} jobs are files in <span className="mono">{selectedEnv?.jobs_folder}/</span> on the <span className="mono">{selectedEnv?.branch}</span> branch. Saving opens a pull request into <span className="mono">{selectedEnv?.branch}</span> with this job's file;
                  the job goes live when that pull request is merged. Nothing runs because of the merge.
                </div>
              )}
            </div>
          )}
          {!envIds.length && (<div className="field"><label>Target override</label><Combobox ariaLabel="Target override" value={form.target ?? ''} onChange={(v) => set('target', v)} placeholder="Project default"
            options={[{ value: '', label: 'Project default' }, ...(picks?.connections ?? []).map((c) => ({ value: c, label: c }))]} /><div className="hint">Optional: a different output in profiles.yml to run against.</div></div>)}
          {envIds.length > 0 && <div className="hint" style={{ marginBottom: 8 }}>Runs on the connection and branch of this environment. It cannot be pointed at another target.</div>}
          <div className="field">
            <label>How results are published</label>
            <Combobox ariaLabel="How results are published" value={form.publish_mode ?? 'direct'} onChange={(v) => set('publish_mode', v as 'direct' | 'wap')}
              options={[{ value: 'direct', label: 'Straight into the live schemas (dbt default)' }, { value: 'wap', label: 'Safely: build a hidden copy, test it, swap it in only if everything passes' }]} />
            {form.publish_mode === 'wap'
              ? <div className="hint">The dbt steps build the whole project into a hidden copy of the schema (name + __wap). Only when every step and test passed is the copy swapped in, in one transaction, so people never read half-built or failing data. If anything fails, the live tables stay as they were and the hidden copy is kept until the next run. PostgreSQL and DuckDB. Steps cannot select models, incremental models are rebuilt in full, snapshots are not allowed.</div>
              : <div className="hint">dbt writes straight into the live schemas, so a failing test is found after the data is already there.</div>}
          </div>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}><input type="checkbox" checked={!!form.deps_first} onChange={(e) => set('deps_first', e.target.checked)} /> Always run dbt deps before the first dbt step</label>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center' }} title="After a successful run, profile the models it built and the sources its dlt pipelines load into. Only new rows are read where a table has a column that says when a row arrived."><input type="checkbox" checked={!!form.profile_after} onChange={(e) => set('profile_after', e.target.checked)} /> Profile what this job built or loaded (only new rows)</label>
          <div className="hint" style={{ marginBottom: 8 }}>Off: Eltmo still runs dbt deps first when packages are missing or packages.yml changed since the last install. On: every run installs packages, which takes a few seconds more.</div>
          {!envIds.length && <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}><input type="checkbox" checked={form.pull_first} onChange={(e) => set('pull_first', e.target.checked)} /> Pull the latest commits from the remote before each run</label>}
        </div>

        <div className="panel">
          <h2>Environment variables</h2>
          <p className="hint" style={{ marginTop: -6 }}>For this job only. They override the environment's variables of the same name. Secrets are masked in logs.{asFile && ` They are not kept in the job file: an admin sets them on the job's page${jobId ? '' : ' once the pull request is merged'}.`}</p>
          {!asFile && <EnvVarsEditor value={form.env_vars} onChange={(env_vars) => set('env_vars', env_vars)} />}
        </div>

        <div className="panel">
          <h2>When it runs</h2>
          <div className="field">
            <label>Schedule</label>
            <Combobox ariaLabel="Schedule" value={cronIsPreset ? form.schedule ?? '' : 'custom'} onChange={(v) => set('schedule', v === 'custom' ? '30 5 * * *' : v)}
              options={[...CRON_PRESETS.map(([c, l]) => ({ value: c, label: l })), { value: 'custom', label: 'Custom cron expression…' }]} />
            {!cronIsPreset && <input className="mono" style={{ marginTop: 6 }} value={form.schedule ?? ''} onChange={(e) => set('schedule', e.target.value)} placeholder="min hour day month weekday" />}
            {form.schedule && <div className="hint">{describeCron(form.schedule, form.timezone)}</div>}
          </div>
          {envIds.length > 0 && (
            <div className="field">
              <label style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
                <input type="checkbox" style={{ width: 'auto' }} checked={!!form.run_on_change} onChange={(e) => set('run_on_change', e.target.checked)} />
                Also run when the environment's branch changes (a pull request is merged into it)
              </label>
              <div className="hint">Off by default: merging only moves code. Turn it on for a job that should rebuild right after a merge, e.g. a Staging build with "Only what changed".</div>
            </div>
          )}
          <div className="field">
            <label>Time zone</label>
            <Combobox ariaLabel="Time zone" value={form.timezone} onChange={(v) => set('timezone', v)} options={TIMEZONES.map((t) => ({ value: t, label: t }))} />
          </div>
          <div className="field">
            <label>Run after these jobs succeed</label>
            <Combobox multiple ariaLabel="Run after these jobs succeed" placeholder="None (runs on its schedule or by hand). Type to search jobs" emptyText="No other jobs match"
              value={form.depends_on.map(String)} onChange={(v) => set('depends_on', v.map(Number))}
              options={others.map((j) => ({ value: String(j.id), label: depLabel(j) }))} />
            <div className="hint">Builds a DAG of jobs, including jobs of other dbt projects in the same repo. The job starts when all of them have succeeded.</div>
          </div>
          <div className="field">
            <label>Run when new data arrives</label>
            {(form.data_triggers ?? []).map((t, i) => {
              const upd = (patch: Partial<DataTrigger>) => set('data_triggers', (form.data_triggers ?? []).map((x, k) => (k === i ? { ...x, ...patch } : x)))
              return (
                <div className="row" key={i} style={{ marginBottom: 6, alignItems: 'center' }}>
                  <div style={{ width: 190 }}><Combobox ariaLabel="Kind of data trigger" value={t.kind} onChange={(v) => upd(v === 'dlt' ? { kind: 'dlt', pipeline: pipelines[0]?.name ?? '', source: undefined } : { kind: 'source', source: '', pipeline: undefined })}
                    options={[{ value: 'dlt', label: 'A dlt pipeline loads rows' }, { value: 'source', label: 'A dbt source gets new rows' }]} /></div>
                  <div style={{ flex: 1 }}>
                    {t.kind === 'dlt'
                      ? <Combobox ariaLabel="dlt pipeline" value={t.pipeline ?? ''} onChange={(v) => upd({ pipeline: v })} placeholder="Pick a pipeline" emptyText="No pipelines in ingest/"
                          options={pipelines.map((p) => ({ value: p.name, label: p.name }))} />
                      : <input aria-label="dbt source" className="mono" value={t.source ?? ''} onChange={(e) => upd({ source: e.target.value })} placeholder="source_name.table_name, e.g. raw.orders" />}
                  </div>
                  <button className="btn" type="button" aria-label="Remove this trigger" onClick={() => set('data_triggers', (form.data_triggers ?? []).filter((_, k) => k !== i))}>Remove</button>
                </div>
              )
            })}
            <button className="btn" type="button" onClick={() => set('data_triggers', [...(form.data_triggers ?? []), { kind: 'dlt', pipeline: pipelines[0]?.name ?? '' }])}>Add a data trigger</button>
            {!!form.data_triggers?.length && (
              <div className="row" style={{ marginTop: 8, alignItems: 'center' }}>
                <label style={{ margin: 0 }}>Wait at least</label>
                <input type="number" min={0} max={1440} style={{ width: 80 }} aria-label="Minutes between data-triggered runs" value={form.min_gap_minutes ?? 5} onChange={(e) => set('min_gap_minutes', Number(e.target.value))} />
                <span>minutes between runs started by data</span>
              </div>
            )}
            <div className="hint">Instead of guessing a time, start the job as soon as its data is there. A dlt pipeline counts when a load brings rows; a dbt source counts when its newest row (its loaded_at_field, or else its row count) changes. Eltmo looks about once a minute, and a burst of loads starts one run. Runs started this way show "data" as their trigger.</div>
          </div>
          <label style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 12 }}><input type="checkbox" checked={form.enabled} onChange={(e) => set('enabled', e.target.checked)} /> Enabled (unchecked pauses the schedule and dependencies)</label>

          <h2 style={{ marginTop: 16 }}>If something goes wrong</h2>
          <div className="row">
            <div className="field" style={{ flex: 1 }}><label>Retries per step</label><input type="number" min={0} max={5} value={form.retries} onChange={(e) => set('retries', Number(e.target.value))} />
              <div className="hint">{form.retries === 0 ? 'No retries: a failed step fails the job.' : `A failed step is tried up to ${form.retries + 1} times in all (1 run + ${form.retries} ${form.retries === 1 ? 'retry' : 'retries'}).`}</div></div>
            <div className="field" style={{ flex: 1 }}><label>Wait between retries (s)</label><input type="number" min={0} max={3600} value={form.retry_delay} onChange={(e) => set('retry_delay', Number(e.target.value))} /></div>
            <div className="field" style={{ flex: 1 }}><label>Time limit (min)</label><input type="number" min={1} value={form.timeout_minutes ?? ''} placeholder="none" onChange={(e) => set('timeout_minutes', e.target.value ? Number(e.target.value) : null)} /></div>
          </div>
          <div className="field">
            <label>Page when it fails</label>
            {alertInfo?.channels.length ? alertInfo.channels.map((c) => (
              <label key={c.id} className="row chk" style={{ marginRight: 12, display: 'inline-flex' }}>
                <input type="checkbox" checked={form.alert_channel_ids.includes(c.id)}
                  onChange={(e) => set('alert_channel_ids', e.target.checked ? [...form.alert_channel_ids, c.id] : form.alert_channel_ids.filter((x) => x !== c.id))} /> {c.name}
              </label>
            )) : <span className="hint">No alert channels yet: add PagerDuty, Opsgenie or email under <a href={`/p/${projectId}/alerts`}>Alerts and SLAs</a>.</span>}
            <div className="hint">Pages each time a run fails, and resolves the page when the job next succeeds.</div>
          </div>
          <div className="field">
            <label>Alert webhook</label>
            {!asFile && <input value={form.notify_url ?? ''} onChange={(e) => set('notify_url', e.target.value)} placeholder="https://hooks.slack.com/services/…" />}
            <div className="hint">{asFile && "Not kept in the job file: an admin sets it on the job's page. "}Works with Slack and Microsoft Teams incoming webhooks, or any service that accepts JSON.</div>
          </div>
          <div className="field">
            <label>Send alerts</label>
            <Combobox ariaLabel="Send alerts" value={form.notify_on} onChange={(v) => set('notify_on', v as Form['notify_on'])}
              options={[{ value: 'failure', label: 'When the job fails' }, { value: 'always', label: 'After every run' }, { value: 'never', label: 'Never' }]} />
          </div>
        </div>
      </div>
    </>
  )
}
