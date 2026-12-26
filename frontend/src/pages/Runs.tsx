import { useState } from 'react'
import { Link, useNavigate, useOutletContext, useParams } from 'react-router-dom'
import { api, type RunSummary, type Project } from '../api'
import { useSession } from '../components/auth'
import { Empty, Status, fmtSecs, fmtTime, useApi, Pending } from '../components/common'
import { ActionBar } from '../components/ui'

export default function Runs() {
  const { projectId } = useParams()
  const navigate = useNavigate()
  const { me } = useSession()
  // the environment picker decides: Development shows workspace runs; Staging, Production and the like show that
  // environment's own runs (its job steps), read-only
  const { project } = useOutletContext<{ project?: Project }>()
  const envView = !!project?.read_only
  // your own work first; job steps belong to their job run (Jobs), so they only show when asked for
  const [scope, setScope] = useState(me.auth_enabled ? 'mine' : 'all')
  const { data: runs, error, reload } = useApi<RunSummary[]>(`/api/projects/${projectId}/runs?scope=${scope}&limit=500`, [scope, project?.environment?.id])
  const [msg, setMsg] = useState<string | null>(null)
  // filters, applied to the latest 500 runs
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [by, setBy] = useState('')
  const [branch, setBranch] = useState('')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const who = (r: RunSummary) => (r.source === 'job' ? 'job' : r.username ?? r.source)
  const base = (runs ?? []).filter((r) => envView || scope === 'main' || r.source !== 'job')
  const opts = (f: (r: RunSummary) => string | null | undefined) => [...new Set(base.map(f).filter(Boolean) as string[])].sort()
  const day = (iso: string) => iso.slice(0, 10)
  const shown = base.filter((r) => (!q || r.command.toLowerCase().includes(q.toLowerCase()))
    && (!status || r.status === status) && (!by || who(r) === by) && (!branch || r.git_branch === branch)
    && (!from || day(r.started_at) >= from) && (!to || day(r.started_at) <= to))
  const filtered = !!(q || status || by || branch || from || to)
  const importLatest = async () => {
    try {
      const r = await api.post<{ imported: boolean }>(`/api/projects/${projectId}/runs/import`)
      setMsg(r.imported ? 'Imported the latest run_results.json.' : 'That run is already in the history.')
      reload()
    } catch (e) {
      setMsg((e as Error).message)
    }
  }
  return (
    <>
      <div className="page-head">
        <div><h1>Run history</h1><div className="sub">{envView ? <>Every dbt and dlt command that ran in {project?.environment?.name ?? 'this environment'}, newest first. Each belongs to a job run on <Link to={`/p/${projectId}/jobs`}>Jobs</Link>.</> : <>dbt commands run in workspaces, plus imported runs. Scheduled and environment runs are on <Link to={`/p/${projectId}/jobs`}>Jobs</Link>.</>}</div></div>
        <ActionBar>
          {me.auth_enabled && !envView && (
            <select value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Show">
              <option value="mine">My workspace</option>
              <option value="all">Everyone's workspaces</option>
              <option value="main">Job steps and main checkout</option>
            </select>
          )}
          {!envView && <button onClick={importLatest} title="Record a run made outside the app, from target/run_results.json">Import run_results.json</button>}
          <button onClick={reload}>Refresh</button>
        </ActionBar>
      </div>
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      {!!base.length && (
        <div className="filters" style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center', marginBottom: 10 }} data-testid="run-filters">
          <input placeholder="Search commands" value={q} onChange={(e) => setQ(e.target.value)} style={{ minWidth: 200 }} aria-label="Search commands" />
          <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status"><option value="">Any status</option>{opts((r) => r.status).map((v) => <option key={v}>{v}</option>)}</select>
          <select value={by} onChange={(e) => setBy(e.target.value)} aria-label="Started by"><option value="">Anyone</option>{opts(who).map((v) => <option key={v}>{v}</option>)}</select>
          <select value={branch} onChange={(e) => setBranch(e.target.value)} aria-label="Branch"><option value="">Any branch</option>{opts((r) => r.git_branch).map((v) => <option key={v}>{v}</option>)}</select>
          <label className="hint" style={{ display: 'flex', gap: 4, alignItems: 'center' }}>From <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
          <label className="hint" style={{ display: 'flex', gap: 4, alignItems: 'center' }}>to <input type="date" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          {filtered && <button className="ghost" onClick={() => { setQ(''); setStatus(''); setBy(''); setBranch(''); setFrom(''); setTo('') }}>Clear</button>}
          <span className="hint">{shown.length} of {base.length}</span>
        </div>
      )}
      {!runs ? <Pending error={error} /> : shown.length ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>#</th><th>Command</th><th>Status</th><th>Passed</th><th>Failed</th><th>Warn</th><th>Skipped</th><th>Started</th><th>Duration</th><th>By</th><th>Branch</th></tr></thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.id} className="click" onClick={() => navigate(`/p/${projectId}/runs/${r.id}`)}>
                  <td className="nowrap">#{r.id}</td>
                  <td className="mono">{r.command}</td>
                  <td><Status value={r.status} /></td>
                  {/* a dlt load has no dbt nodes: counts would read as "0 passed" */}
                  <td>{r.command.startsWith('dlt ') ? '–' : r.passed}</td>
                  <td style={{ color: r.failed ? 'var(--bad)' : undefined }}>{r.command.startsWith('dlt ') ? '–' : r.failed}</td>
                  <td>{r.command.startsWith('dlt ') ? '–' : r.warned}</td>
                  <td>{r.command.startsWith('dlt ') ? '–' : r.skipped}</td>
                  <td>{fmtTime(r.started_at)}</td>
                  <td>{fmtSecs(r.elapsed)}</td>
                  <td>{r.source === 'job' ? (r.job_run_id
                    ? <Link to={`/p/${projectId}/jobs/runs/${r.job_run_id}`} onClick={(e) => e.stopPropagation()}><span className="badge b-info">job run #{r.job_run_id}</span></Link>
                    : <span className="badge b-info">job</span>) : r.username ?? r.source}</td>
                  <td className="mono" style={{ fontSize: 12 }}>{r.git_branch ?? '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        filtered ? <Empty>No runs match these filters.</Empty> : <Empty>No runs yet. Start one from Develop.</Empty>
      )}
    </>
  )
}
