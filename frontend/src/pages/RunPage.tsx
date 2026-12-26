import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type RunDetail } from '../api'
import { FailureBox } from '../components/FailureBox'
import { LogView, RunConsole } from '../components/RunConsole'
import { Status, fmtSecs, fmtTime, shortId, useApi, Pending } from '../components/common'
import { ActionBar } from '../components/ui'

export default function RunPage() {
  const { projectId, runId } = useParams()
  const { data: run, error, reload } = useApi<RunDetail>(`/api/runs/${runId}`)
  const navigate = useNavigate()
  const [filter, setFilter] = useState('all')
  const [err, setErr] = useState<string | null>(null)
  if (!run) return <Pending error={error} />
  const fromJob = run.source === 'job' || (run.workspace ?? '').startsWith('env:') || (run.workspace ?? '').startsWith('ci:')
  const redo = async (onlyFailed: boolean) => {
    setErr(null)
    try {
      const r = await api.post<{ id: number }>(`/api/projects/${projectId}/runs/${run.id}/rerun`, { only_failed: onlyFailed })
      navigate(`/p/${projectId}/runs/${r.id}`)
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const nodes = run.nodes.filter((n) =>
    filter === 'all' ? true : filter === 'failed' ? ['error', 'fail', 'runtime error', 'warn'].includes(n.status) : n.resource_type === filter,
  )
  const maxTime = Math.max(0.001, ...run.nodes.map((n) => n.execution_time ?? 0))
  return (
    <>
      <div className="page-head">
        <div>
          <div className="row"><h1>Run #{run.id}</h1><Status value={run.status} /></div>
          <div className="sub mono">{run.command}</div>
        </div>
        <ActionBar>{run.job_run_id ? <Link className="button primary" to={`/p/${projectId}/jobs/runs/${run.job_run_id}`}>← Back to job run #{run.job_run_id}</Link> : null}<Link className="button" to={`/p/${projectId}/runs`}>All runs</Link></ActionBar>
      </div>
      {run.failure && (
        <FailureBox
          failure={run.failure}
          projectId={projectId!}
          runId={run.id}
          actions={!fromJob && ['build', 'run', 'test', 'seed', 'snapshot'].includes(run.failure.command) && (
            <>
              {run.failure.retry_select && <button className="primary" onClick={() => redo(true)} title="Run only the models that failed or were skipped">Retry failed and skipped</button>}
              <button onClick={() => redo(false)}>Run again</button>
            </>
          )}
        />
      )}
      {err && <div className="error">{err}</div>}
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{fmtSecs(run.elapsed)}</div><div className="l">Duration</div></div>
        {run.nodes.length > 0 && <>
        <div className="panel stat"><div className="v">{run.nodes.filter((n) => ['success', 'pass'].includes(n.status)).length}</div><div className="l">Succeeded</div></div>
        <div className="panel stat"><div className="v" style={{ color: 'var(--bad)' }}>{run.nodes.filter((n) => ['error', 'fail', 'runtime error'].includes(n.status)).length}</div><div className="l">Failed</div></div>
        </>}
        <div className="panel stat"><div className="v">{fmtTime(run.started_at)}</div><div className="l">Started ({run.source})</div></div>
      </div>
      {run.nodes.length > 0 && (
        <div className="panel">
          <div className="toolbar">
            {['all', 'failed', 'model', 'test', 'seed'].map((f) => (
              <button key={f} className={filter === f ? 'primary' : ''} onClick={() => setFilter(f)}>{f}</button>
            ))}
          </div>
          <div className="table-wrap" style={{ maxHeight: 420 }}>
            <table>
              <thead><tr><th>Node</th><th>Type</th><th>Status</th><th style={{ width: 220 }}>Time</th><th>Rows</th><th>Message</th></tr></thead>
              <tbody>
                {nodes.map((n) => (
                  <tr key={n.unique_id}>
                    <td className="mono"><Link to={`/p/${projectId}/catalog/${encodeURIComponent(n.unique_id)}`}>{shortId(n.unique_id)}</Link></td>
                    <td>{n.resource_type}</td>
                    <td><Status value={n.status} /></td>
                    <td>
                      <div className="row" style={{ flexWrap: 'nowrap' }}>
                        <div style={{ height: 6, borderRadius: 3, background: 'var(--accent)', width: `${((n.execution_time ?? 0) / maxTime) * 140}px`, minWidth: 2 }} />
                        <span className="sub">{fmtSecs(n.execution_time)}</span>
                      </div>
                    </td>
                    <td>{n.rows_affected ?? '–'}</td>
                    <td style={{ maxWidth: 360, fontSize: 12.5 }}>{n.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      <div className="panel">
        <h2>Log</h2>
        {['running', 'queued'].includes(run.status) ? <RunConsole runId={run.id} projectId={projectId!} onDone={reload} /> : <LogView text={run.log || 'No log (imported run).'} />}
      </div>
    </>
  )
}
