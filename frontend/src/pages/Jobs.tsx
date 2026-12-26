import dagre from '@dagrejs/dagre'
import { Background, Controls, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from '@xyflow/react'
import { useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, getEnv, type Environment, type Job, type JobRun } from '../api'
import Icon from '../components/Icon'
import { roleAtLeast, useSession } from '../components/auth'
import { Empty, ErrorBox, Status, fmtSecs, fmtTime, useApi, Pending } from '../components/common'
import { TRIGGER_LABEL, describeCron } from '../components/jobs'
import { ActionBar } from '../components/ui'

type JobCardData = { job: Job; here: boolean }

function JobCard({ data }: NodeProps<Node<JobCardData>>) {
  const { job, here } = data
  const st = job.running_job_run_id ? 'run' : job.last_run?.status === 'success' ? 'ok' : job.last_run?.status === 'error' ? 'bad' : ''
  return (
    <div className={`jnode ${st} ${here ? '' : 'other'}`}>
      <Handle type="target" position={Position.Left} />
      <b>{job.name}</b>
      {!here && <div className="hint">{job.project_name}</div>}
      <div className="hint">{job.depends_on.length ? 'After upstream jobs' : describeCron(job.schedule, job.timezone)}</div>
      <Handle type="source" position={Position.Right} />
    </div>
  )
}
const nodeTypes = { job: JobCard }

const KIND_ORDER: Record<string, number> = { development: 0, staging: 1, production: 2 }
const stepsText = (j: Job) => j.steps.map((s) => s.command === 'dlt' ? `dlt ${s.pipeline}` : [s.command, s.select && `-s ${s.select}`].filter(Boolean).join(' ')).join(' → ')

const ago = (s?: string | null) => {
  if (!s) return ''
  const t = new Date(/(?:Z|[+-]\d\d:?\d\d)$/i.test(s) ? s : s + 'Z').getTime()
  const m = Math.max(0, Math.round((Date.now() - t) / 60000))
  return m < 1 ? 'just now' : m < 60 ? `${m}m ago` : m < 48 * 60 ? `${Math.round(m / 60)}h ago` : `${Math.round(m / 1440)}d ago`
}
const DOTCLS: Record<string, string> = { success: 'ok', error: 'bad', failed: 'bad', running: 'run', queued: 'run' }
type SortKey = 'name' | 'last' | 'next'

function graph(all: Job[], projectId: number) {
  // this project's jobs plus any job they connect to in other projects
  const here = all.filter((j) => j.project_id === projectId)
  const ids = new Set(here.map((j) => j.id))
  for (const j of all) {
    if (j.depends_on.some((d) => ids.has(d))) ids.add(j.id)
    if (here.some((h) => h.depends_on.includes(j.id))) ids.add(j.id)
  }
  const jobs = all.filter((j) => ids.has(j.id))
  const g = new dagre.graphlib.Graph()
  g.setGraph({ rankdir: 'LR', nodesep: 20, ranksep: 70 })
  g.setDefaultEdgeLabel(() => ({}))
  jobs.forEach((j) => g.setNode(String(j.id), { width: 210, height: 64 }))
  const edges: Edge[] = []
  jobs.forEach((j) => j.depends_on.filter((d) => ids.has(d)).forEach((d) => {
    g.setEdge(String(d), String(j.id))
    edges.push({ id: `${d}-${j.id}`, source: String(d), target: String(j.id), markerEnd: { type: MarkerType.ArrowClosed }, animated: !!j.running_job_run_id })
  }))
  dagre.layout(g)
  const nodes: Node<JobCardData>[] = jobs.map((j) => {
    const p = g.node(String(j.id))
    return { id: String(j.id), type: 'job', position: { x: p.x - 105, y: p.y - 32 }, data: { job: j, here: j.project_id === projectId } }
  })
  return { nodes, edges }
}

export default function Jobs() {
  const { projectId } = useParams()
  const navigate = useNavigate()
  const { can } = useSession()
  const pid = Number(projectId)
  const { data: jobs, error: loadError, reload } = useApi<Job[]>(`/api/projects/${projectId}/jobs`)
  const { data: envs } = useApi<Environment[]>(`/api/projects/${projectId}/environments`)
  const { data: all } = useApi<Job[]>('/api/jobs', [jobs])
  const { data: runs, reload: reloadRuns } = useApi<JobRun[]>(`/api/projects/${projectId}/job-runs?limit=300`)
  const jobCan = (j: Job, need: 'developer' | 'admin') => (j.my_role ? roleAtLeast(j.my_role, need) : can(need))
  // developers edit jobs in the development environment; everything else needs an admin
  const devEnvIds = new Set((envs ?? []).filter((e) => e.kind === 'development').map((e) => e.id))
  const canEdit = (j: Job) => jobCan(j, j.environment_id != null && devEnvIds.has(j.environment_id) ? 'developer' : 'admin')
  const [error, setError] = useState<string | null>(null)
  const [exportOpen, setExportOpen] = useState(false)
  const dag = useMemo(() => (all ? graph(all, pid) : null), [all, pid])
  const showDag = !!dag && dag.nodes.length > 1 && dag.edges.length > 0

  // the environment picker decides what this page shows: that environment's jobs and runs
  const picked = getEnv(projectId)
  const devId = (envs ?? []).find((e) => e.kind === 'development')?.id
  const show = picked || (devId != null ? String(devId) : 'all')
  // jobs with no environment show in every view, otherwise they could not be edited, run or deleted from Staging or Production
  const inView = (key: string) => key === show || key === 'none'
  // one section per environment, in the order code moves (as on Deploy); jobs with no environment last
  const sections = useMemo(() => {
    const list = [...(envs ?? [])].sort((a, b) => (KIND_ORDER[a.kind] ?? 9) - (KIND_ORDER[b.kind] ?? 9) || a.id - b.id)
    const mine = (jobs ?? []).filter((j) => j.kind !== 'deploy')
    const out: { key: string; env: Environment | null; jobs: Job[] }[] = list.map((e) => ({
      key: String(e.id), env: e, jobs: mine.filter((j) => (j.environment_ids ?? []).includes(e.id)) }))
    const loose = mine.filter((j) => !(j.environment_ids ?? []).length)
    if (loose.length) out.push({ key: 'none', env: null, jobs: loose })
    return out
  }, [envs, jobs])
  const nextEnv = (envs ?? []).find((e) => e.kind !== 'development')  // where a Development job goes next
  const envName = (id?: number | null) => envs?.find((e) => e.id === id)?.name
  // filters for the jobs and the recent runs below
  const [q, setQ] = useState('')
  const [last, setLast] = useState('')
  const [when, setWhen] = useState('')
  const lastOf = (j: Job) => (j.running_job_run_id ? 'running' : j.last_run?.status ?? 'never')
  const jobOk = (j: Job) => (!q || `${j.name} ${j.description ?? ''} ${stepsText(j)}`.toLowerCase().includes(q.toLowerCase()))
    && (!last || lastOf(j) === last)
    && (!when || (when === 'paused' ? !j.enabled : when === 'scheduled' ? j.enabled && (!!j.schedule || j.depends_on.length > 0) : j.enabled && !j.schedule && !j.depends_on.length))
  const filtered = !!(q || last || when)
  const [sort, setSort] = useState<SortKey>('name')
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({})
  // each job's recent runs (newest first), for the history dots and average time
  const runsOf = useMemo(() => {
    const m = new Map<number, JobRun[]>()
    for (const r of runs ?? []) m.set(r.job_id, [...(m.get(r.job_id) ?? []), r])
    return m
  }, [runs])
  const lastTime = (j: Job) => j.last_run?.started_at ?? j.last_run?.queued_at ?? ''
  const sortJobs = (list: Job[]) => [...list].sort((a, b) =>
    sort === 'last' ? lastTime(b).localeCompare(lastTime(a))
      : sort === 'next' ? (a.next_run_at ?? '9').localeCompare(b.next_run_at ?? '9')
        : a.name.localeCompare(b.name))
  const setEnabled = async (j: Job, enabled: boolean) => {
    setError(null)
    try { await api.post(`/api/jobs/${j.id}/enabled`, { enabled }); reload() } catch (e) { setError((e as Error).message) }
  }
  const canPause = (j: Job) => canEdit(j) && j.kind !== 'deploy' && (!j.from_files || j.source !== 'repo')
  // counts for the quick filter chips, over the environment being shown
  const shownJobs = (jobs ?? []).filter((j) => j.kind !== 'deploy' && (show === 'all' || (j.environment_ids ?? []).map(String).includes(show) || (!(j.environment_ids ?? []).length)))
  const counts = {
    all: shownJobs.length,
    error: shownJobs.filter((j) => lastOf(j) === 'error').length,
    running: shownJobs.filter((j) => lastOf(j) === 'running').length,
    paused: shownJobs.filter((j) => !j.enabled).length,
  }
  const canCreateIn = (e: Environment | null) => can(e?.kind === 'development' || e?.jobs_from_files ? 'developer' : 'admin')
  const [synced, setSynced] = useState<string | null>(null)
  const sync = async (e: Environment) => {
    setError(null); setSynced(null)
    try {
      const r = await api.post<{ created: string[]; updated: string[]; removed: string[]; errors: { file: string; error: string }[] }>(
        `/api/projects/${projectId}/environments/${e.id}/jobs/sync`, {})
      setSynced(`${e.name}: ${r.created.length} added, ${r.updated.length} checked, ${r.removed.length} paused` +
        (r.errors.length ? `. Problems: ${r.errors.map((x) => `${x.file}: ${x.error}`).join('; ')}` : ''))
      reload()
    } catch (err) {
      setError((err as Error).message)
    }
  }

  const trigger = async (job: Job, environmentId?: number) => {
    setError(null)
    try {
      const jr = await api.post<JobRun>(`/api/jobs/${job.id}/trigger`, environmentId ? { environment_id: environmentId } : {})
      if (jr.status === 'skipped') setError(jr.error)
      else if (jr.also?.length) navigate(`/p/${projectId}/jobs/${job.id}`)  // one run per environment: watch them together
      else navigate(`/p/${projectId}/jobs/runs/${jr.id}`)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Jobs</h1>
          <div className="sub">Scheduled loads and builds, with retries, alerts and dependencies between jobs. Code reaches an environment through pull requests (see <Link to={`/p/${projectId}/deploy`}>Deploy</Link>); jobs run it.</div>
        </div>
        <ActionBar>
          {!!jobs?.length && (
            <div className="menu-wrap">
              <button onClick={() => setExportOpen(!exportOpen)}><Icon name="download" size={14} /> Export to Airflow</button>
              {exportOpen && (
                <div className="menu" style={{ width: 340 }}>
                  <a className="button" style={{ width: '100%', justifyContent: 'flex-start' }} href={`/api/projects/${projectId}/jobs/airflow?style=cosmos`}>
                    <div><b>Airflow runs dbt (Cosmos)</b><div className="hint">Each model and test becomes an Airflow task.</div></div>
                  </a>
                  <a className="button" style={{ width: '100%', justifyContent: 'flex-start', marginTop: 8 }} href={`/api/projects/${projectId}/jobs/airflow?style=api`}>
                    <div><b>Airflow triggers Eltmo</b><div className="hint">Airflow schedules; Eltmo runs the job. Needs an API token.</div></div>
                  </a>
                </div>
              )}
            </div>
          )}
          {can('developer') && <button className="primary" onClick={() => navigate(`/p/${projectId}/jobs/new`)}><Icon name="plus" size={14} /> New job</button>}
        </ActionBar>
      </div>
      <ErrorBox error={error} />
      {synced && <div className="panel hint" style={{ marginBottom: 12 }}>{synced}</div>}

      {showDag && dag && (
        <details className="panel" style={{ marginBottom: 16 }}>
          <summary style={{ cursor: 'pointer' }}><b>Job dependencies</b> <span className="hint">{dag.nodes.length} jobs, {dag.edges.length} links · click to show</span></summary>
          <div className="jobgraph" style={{ marginTop: 10 }}>
            <ReactFlow nodes={dag.nodes} edges={dag.edges} nodeTypes={nodeTypes} fitView fitViewOptions={{ maxZoom: 1 }}
              nodesConnectable={false} proOptions={{ hideAttribution: true }}
              onNodeClick={(_, n) => { const j = (n.data as JobCardData).job; if (j.project_id === pid && canEdit(j)) navigate(`/p/${projectId}/jobs/${j.id}/edit`) }}>
              <Background gap={20} color="#dfe6e0" />
              <Controls showInteractive={false} />
            </ReactFlow>
          </div>
        </details>
      )}

      {!jobs ? <Pending error={loadError} /> : !jobs.filter((j) => j.kind !== 'deploy').length ? (
        <Empty>
          <p>No jobs yet. A job runs dlt loads and dbt commands in order, on a schedule or after other jobs, in an environment (its branch and database).</p>
          {can('developer') ? <p><button className="primary" onClick={() => navigate(`/p/${projectId}/jobs/new`)}>Create the first job</button></p>
            : <p>Ask an admin to create one.</p>}
        </Empty>
      ) : (
        <>
          <div className="filters" style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }} data-testid="job-filters">
            <input placeholder="Search jobs" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 200 }} aria-label="Search jobs" />
            <select value={last} onChange={(e) => setLast(e.target.value)} aria-label="Last run">
              <option value="">Any last run</option><option value="success">success</option><option value="error">error</option>
              <option value="running">running</option><option value="cancelled">cancelled</option><option value="never">never run</option>
            </select>
            <select value={when} onChange={(e) => setWhen(e.target.value)} aria-label="Schedule">
              <option value="">Any schedule</option><option value="scheduled">Scheduled or after other jobs</option>
              <option value="manual">By hand only</option><option value="paused">Paused</option>
            </select>
            <select value={sort} onChange={(e) => setSort(e.target.value as SortKey)} aria-label="Sort jobs">
              <option value="name">Sort: name</option><option value="last">Sort: last run</option><option value="next">Sort: next run</option>
            </select>
            <span className="jchips">
              <button className={'chip' + (!last && !when ? ' on' : '')} onClick={() => { setLast(''); setWhen('') }}>All {counts.all}</button>
              {counts.error > 0 && <button className={'chip bad' + (last === 'error' ? ' on' : '')} onClick={() => { setLast('error'); setWhen('') }}>Failing {counts.error}</button>}
              {counts.running > 0 && <button className={'chip' + (last === 'running' ? ' on' : '')} onClick={() => { setLast('running'); setWhen('') }}>Running {counts.running}</button>}
              {counts.paused > 0 && <button className={'chip' + (when === 'paused' ? ' on' : '')} onClick={() => { setWhen('paused'); setLast('') }}>Paused {counts.paused}</button>}
            </span>
            {filtered && <button className="ghost" onClick={() => { setQ(''); setLast(''); setWhen('') }}>Clear</button>}
          </div>
          {sections.filter((sec) => show === 'all' || inView(sec.key)).map((sec) => ({ ...sec, jobs: sortJobs(sec.jobs.filter(jobOk)) })).map((sec) => (
            <div key={sec.key} className="panel table-wrap" style={{ marginBottom: 16 }}>
              <div className="spread">
                <h2 style={{ margin: 0 }}>
                  <button className="ghost jcollapse" aria-label={collapsed[sec.key] ? 'Expand section' : 'Collapse section'} onClick={() => setCollapsed({ ...collapsed, [sec.key]: !collapsed[sec.key] })}>{collapsed[sec.key] ? '▸' : '▾'}</button>
                  {sec.env ? <span className={'badge kind-badge ' + sec.env.kind}>{sec.env.name}</span> : 'No environment'}{' '}
                  <span className="hint" style={{ fontWeight: 400 }}>
                    {sec.env?.branch ? <>branch <span className="mono">{sec.env.branch}</span></> : 'main checkout'}
                    {sec.env?.kind === 'production' && ' · admins run jobs here'}
                  </span>
                </h2>
                {sec.env && canCreateIn(sec.env) && (
                  <button className="ghost" onClick={() => navigate(`/p/${projectId}/jobs/new?env=${sec.env!.id}`)}><Icon name="plus" size={13} /> New job here</button>
                )}
                {sec.env?.jobs_from_files && can('admin') && (
                  <button className="ghost" onClick={() => sec.env && sync(sec.env)}><Icon name="refresh" size={13} /> Sync from repo</button>
                )}
              </div>
              {sec.env?.jobs_from_files && (
                <div className="hint" style={{ margin: '6px 0' }}>
                  Jobs here are files in <span className="mono">{sec.env.jobs_folder}/</span> on the <span className="mono">{sec.env.branch}</span> branch, so changes are reviewed on the pull request.
                  Use <b>New job here</b> or <b>Edit</b> to propose a change: it opens a pull request into <span className="mono">{sec.env.branch}</span>, and the job goes live when it is merged.
                </div>
              )}
              {sec.env?.kind === 'development' && sec.jobs.length > 0 && nextEnv?.jobs_from_files && can('developer') && (
                <div className="hint" style={{ margin: '6px 0' }}>
                  Jobs here are saved in Eltmo, not in your branch, so they do not show on the Git page. To run one in {nextEnv.name}, open it and press <b>Send to {nextEnv.name}</b>, or <b>Save as file</b> to commit it together with your models.
                </div>
              )}
              {collapsed[sec.key] ? <div className="hint">{sec.jobs.length} job{sec.jobs.length === 1 ? '' : 's'} hidden</div> : sec.jobs.length ? (
                <table className="jobs-table">
                  <thead><tr><th>Job</th><th>When</th><th>Last run</th><th>Recent</th><th /></tr></thead>
                  <tbody>
                    {sec.jobs.map((j) => {
                      const hist = (runsOf.get(j.id) ?? []).filter((r) => !r.environment_id || !sec.env || r.environment_id === sec.env.id)
                      const done = hist.filter((r) => r.elapsed != null && r.status === 'success')
                      const avg = done.length ? done.reduce((t, r) => t + (r.elapsed ?? 0), 0) / done.length : null
                      const when = j.depends_on.length
                        ? `After ${j.depends_on.map((d) => all?.find((x) => x.id === d)?.name ?? `#${d}`).join(', ')}`
                        : describeCron(j.schedule, j.timezone)
                      const extra = [j.run_on_change && 'on branch change', !!j.data_triggers?.length && 'on new data', j.publish_mode === 'wap' && 'safe publish', j.retries > 0 && `retries ${j.retries}×`].filter(Boolean).join(' · ')
                      return (
                      <tr key={j.id} className={j.enabled ? '' : 'paused-row'}>
                        <td className="jcell-name">
                          <Link to={`/p/${projectId}/jobs/${j.id}`} style={{ wordBreak: 'normal' }}><b>{j.name}</b></Link> {!j.enabled && <span className="badge b-warn">paused</span>}{' '}
                          {j.source === 'repo' && <span className="badge" title={j.source_file ?? ''}>from file</span>}
                          {j.source === 'repo-removed' && <span className="badge b-warn" title="Its file was removed from the branch">file removed</span>}
                          <div className="hint mono jsteps" title={`${j.description ? j.description + '\n' : ''}${stepsText(j)}`}>{stepsText(j)}</div>
                        </td>
                        <td className="jcell-when" title={[when, extra, j.next_run_at && `next ${fmtTime(j.next_run_at)}`].filter(Boolean).join(' · ')}>
                          <div>{when}</div>
                          <div className="hint">{j.enabled && j.next_run_at ? `next ${fmtTime(j.next_run_at)}` : ''}{j.enabled && j.next_run_at && extra ? ' · ' : ''}{extra}</div>
                        </td>
                        <td className="nowrap">
                          {j.running_job_run_id ? <Link to={`/p/${projectId}/jobs/runs/${j.running_job_run_id}`}><Status value="running" /></Link>
                            : j.last_run ? <Link to={`/p/${projectId}/jobs/${j.id}`} title={fmtTime(j.last_run.started_at ?? j.last_run.queued_at)}><Status value={j.last_run.status} /> <span className="hint">{ago(j.last_run.started_at ?? j.last_run.queued_at)}</span></Link>
                            : <span className="hint">never</span>}
                        </td>
                        <td className="nowrap" title={avg != null ? `Average ${fmtSecs(avg)} over ${done.length} successful runs` : 'No finished runs yet'}>
                          <span className="jhist">{hist.slice(0, 8).reverse().map((r) => (
                            <Link key={r.id} to={`/p/${projectId}/jobs/runs/${r.id}`} className={'dot ' + (DOTCLS[r.status] ?? '')} title={`#${r.id} ${r.status} · ${fmtTime(r.started_at ?? r.queued_at)}`} aria-label={`Run ${r.id} ${r.status}`} />
                          ))}</span>
                          {avg != null && <span className="hint"> avg {fmtSecs(avg)}</span>}
                        </td>
                        <td className="actions-cell" style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                          {jobCan(j, sec.env?.kind === 'production' ? 'admin' : 'developer') && (
                            <button disabled={!!j.running_job_run_id || !j.enabled} title={j.enabled ? 'Run now' : 'Resume the job to run it'} aria-label="Run now" onClick={() => trigger(j, sec.env?.id)}><Icon name="play" size={13} /> Run</button>
                          )}
                          {canPause(j) && <button className="ghost" style={{ marginLeft: 4 }} onClick={() => setEnabled(j, !j.enabled)}>{j.enabled ? 'Pause' : 'Resume'}</button>}
                          {((canEdit(j) && (!j.from_files || j.source === 'repo-removed')) || (j.from_files && j.source !== 'repo-removed' && jobCan(j, 'developer'))) && <button className="ghost" style={{ marginLeft: 4 }} onClick={() => navigate(`/p/${projectId}/jobs/${j.id}/edit`)}>Edit</button>}
                        </td>
                      </tr>
                    )})}
                  </tbody>
                </table>
              ) : <div className="hint" style={{ marginTop: 8 }}>{filtered ? 'No jobs here match these filters.' : 'No jobs run here yet.'}</div>}
            </div>
          ))}
        </>
      )}

      {!!runs?.length && (
        <div className="panel">
          <div className="spread"><h2>Recent job runs <span className="hint" style={{ fontWeight: 400 }}>latest 10 · all on the Run history tab</span></h2><button className="ghost" onClick={() => { reload(); reloadRuns() }}><Icon name="refresh" size={14} /> Refresh</button></div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Job</th><th>Environment</th><th>Status</th><th>Started</th><th>Duration</th><th>Trigger</th><th>Attempts</th></tr></thead>
              <tbody>
                {runs.filter((r) => (show === 'all' || inView(String(r.environment_id ?? 'none')))
                  && (!q || (r.job_name ?? '').toLowerCase().includes(q.toLowerCase())) && (!last || last === 'never' || r.status === last)).slice(0, 10).map((r) => (
                  <tr key={r.id} className="click" onClick={() => navigate(`/p/${projectId}/jobs/runs/${r.id}`)}>
                    <td className="nowrap">#{r.id}</td><td>{r.job_name}</td><td>{envName(r.environment_id) ?? <span className="hint">–</span>}</td><td><Status value={r.status} /></td>
                    <td>{fmtTime(r.started_at ?? r.queued_at)}</td><td>{fmtSecs(r.elapsed)}</td>
                    <td>{TRIGGER_LABEL[r.trigger] ?? r.trigger}{r.triggered_by && r.trigger !== 'schedule' ? ` · ${r.triggered_by}` : ''}</td>
                    <td>{r.attempt}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  )
}
