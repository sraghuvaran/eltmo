import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type RunDetail } from '../api'
import { Status, fmtSecs } from './common'
import { FailureBox } from './FailureBox'

function colorize(line: string) {
  if (/\b(ERROR|FAIL|Failure|error)\b/.test(line)) return 'err'
  if (/\bWARN\b/.test(line)) return 'warn'
  if (/\b(OK|PASS|Completed successfully)\b/.test(line)) return 'ok'
  return ''
}

export function LogView({ text }: { text: string }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = ref.current
    if (el) el.scrollTop = el.scrollHeight
  }, [text])
  return (
    <div className="log mono" ref={ref}>
      {text.split('\n').map((l, i) => <div key={i} className={colorize(l)}>{l || ' '}</div>)}
    </div>
  )
}

/** Streams a run's log over server-sent events and shows its final status. */
export function RunConsole({ runId, projectId, onDone, failureSummary, onFixMissing }: {
  runId: number; projectId: string; onDone?: (status?: string) => void; failureSummary?: boolean
  /** Offered when a Python run stops on a module that is not installed: add it to the requirements and install */
  onFixMissing?: (module: string) => void
}) {
  const [log, setLog] = useState('')
  const [run, setRun] = useState<RunDetail | null>(null)
  useEffect(() => {
    setLog('')
    setRun(null)
    const es = new EventSource(`/api/runs/${runId}/stream`)
    es.onmessage = (e) => setLog((l) => l + JSON.parse(e.data))
    es.addEventListener('done', async () => {
      es.close()
      const done = await api.get<RunDetail>(`/api/runs/${runId}`)
      setRun(done)
      onDone?.(done.status)
    })
    es.onerror = () => es.close()
    return () => es.close()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId])
  const cancel = () => api.post(`/api/runs/${runId}/cancel`)
  /** Re-read the stored log: the live stream can stall behind a proxy or after the tab slept. */
  const [refreshing, setRefreshing] = useState(false)
  const refresh = async (finish = true) => {
    setRefreshing(true)
    try {
      const r = await api.get<RunDetail>(`/api/runs/${runId}`)
      setLog((l) => (r.log && r.log.length >= l.length ? r.log : l))
      if (finish && !['running', 'queued'].includes(r.status)) { setRun(r); onDone?.(r.status) }
    } finally { setRefreshing(false) }
  }
  useEffect(() => {  // backstop for the stream: pull the stored log every few seconds while the run is going
    if (run) return
    const t = setInterval(() => { refresh().catch(() => {}) }, 5000)
    return () => clearInterval(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId, run])
  return (
    <div className="stack">
      <div className="spread">
        <div className="row">
          <b>Run #{runId}</b>
          <Status value={run?.status ?? 'running'} />
          {run && <span className="sub">{fmtSecs(run.elapsed)}{run.nodes.length > 0 && <> · {run.nodes.filter((n) => ['success', 'pass'].includes(n.status)).length} ok · {run.nodes.filter((n) => ['error', 'fail'].includes(n.status)).length} failed</>}</span>}
        </div>
        <div className="row">
          {!run && <button disabled={refreshing} title="Fetch the latest log from the server" onClick={() => refresh().catch(() => {})}>{refreshing ? 'Refreshing…' : 'Refresh log'}</button>}
          {!run && <button className="danger" onClick={cancel}>Cancel</button>}
          <Link to={`/p/${projectId}/runs/${runId}`}>Details</Link>
        </div>
      </div>
      {failureSummary && run?.status === 'success' && /does not match any enabled nodes|Nothing to do/.test(log) && (
        <div className="warn-box" role="status">{"Nothing ran: dbt found no enabled nodes matching your selection. Check the name. If the file exists, it may be disabled in dbt_project.yml (for example +enabled: \"{{ var('load_source_data', false) }}\"); switch it on with --vars '{\"load_source_data\": true}'."}</div>
      )}
      {onFixMissing && run?.failure?.missing_module && (
        <div className="warn-box" role="alert">
          <b>{run.failure.headline}.</b> {run.failure.hint}{' '}
          <button className="primary" onClick={() => onFixMissing(run.failure!.missing_module!)}>Add {run.failure.missing_module} and install</button>
        </div>
      )}
      {failureSummary && run?.failure && <FailureBox failure={run.failure} projectId={projectId} runId={run.id} />}
      <LogView text={log} />
    </div>
  )
}
