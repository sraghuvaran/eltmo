import dagre from '@dagrejs/dagre'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { ErrorBox, fmtSecs, useApi } from './common'

interface LNode {
  unique_id: string
  name: string
  resource_type: string
  materialized?: string | null
  tags: string[]
  steps: number[]
  status: string
  seconds?: number | null
  rows?: number | null
  message?: string | null
  run_id?: number | null
  tests?: { pass: number; fail: number; warn: number } | null
}
interface JobLineageData {
  ready: boolean
  message?: string
  nodes?: LNode[]
  edges?: { source: string; target: string }[]
  steps?: { index: number; command: string; select: string; exclude: string; count: number }[]
  counts?: Record<string, number>
  total?: number
  truncated?: boolean
}

const COLORS: Record<string, { fill: string; stroke: string; label: string }> = {
  success: { fill: '#cfebdb', stroke: '#2e8b57', label: 'Succeeded' },
  error: { fill: '#ffe7d8', stroke: '#d4551a', label: 'Failed' },
  running: { fill: '#ebe4fc', stroke: '#7c5fd0', label: 'Running' },
  skipped: { fill: '#fbeecb', stroke: '#c98a1a', label: 'Skipped (an upstream model failed)' },
  waiting: { fill: '#ffffff', stroke: '#84918a', label: 'Waiting' },
  not_run: { fill: '#f4f6f3', stroke: '#b3c0b8', label: 'Did not run' },
  planned: { fill: '#ffffff', stroke: '#5f6c66', label: 'Will run' },
}
const W = 200, H = 50

/** The models a job will build, drawn as their lineage; with a run, coloured by how each one did. */
export function JobLineage({ jobId, projectId, runId, tick = 0, live = false, title = 'Models in this job' }: {
  jobId: number; projectId: string; runId?: number | null; tick?: number; live?: boolean; title?: string
}) {
  const [beat, setBeat] = useState(0)
  const busy = useRef(false)
  useEffect(() => {
    if (!live) return
    // poll every 3s, but never start a request while the last one is still running
    const t = setInterval(() => { if (!busy.current) setBeat((n) => n + 1) }, 3000)
    return () => clearInterval(t)
  }, [live])
  const url = `/api/jobs/${jobId}/lineage${runId ? `?job_run_id=${runId}` : ''}`
  const { data, error, loading } = useApi<JobLineageData>(url, [tick, beat, live]) // once more when the run ends, or its last colours stay "waiting"
  busy.current = loading
  const [slow, setSlow] = useState(false)
  useEffect(() => {
    setSlow(false)
    if (data || error) return
    const t = setTimeout(() => setSlow(true), 20000)
    return () => clearTimeout(t)
  }, [url, data, error])
  const [picked, setPicked] = useState<string | null>(null)
  const [step, setStep] = useState<number | null>(null)

  const laid = useMemo(() => {
    if (!data?.ready || !data.nodes) return null
    const shown = data.nodes.filter((n) => step === null || n.steps.includes(step))
    const ids = new Set(shown.map((n) => n.unique_id))
    const g = new dagre.graphlib.Graph()
    g.setGraph({ rankdir: 'LR', nodesep: 14, ranksep: 70, marginx: 10, marginy: 10 })
    g.setDefaultEdgeLabel(() => ({}))
    shown.forEach((n) => g.setNode(n.unique_id, { width: W, height: H }))
    const edges = (data.edges ?? []).filter((e) => ids.has(e.source) && ids.has(e.target))
    edges.forEach((e) => g.setEdge(e.source, e.target))
    dagre.layout(g)
    const gr = g.graph()
    return { shown, edges, pos: (id: string) => g.node(id), width: (gr.width ?? 0) + 20, height: (gr.height ?? 0) + 20 }
  }, [data, step])

  if (!data) return <div className="panel" style={{ marginBottom: 16 }}><h2>{title}</h2>{error ? <ErrorBox error={error} /> : <p className="hint">{slow ? 'Still working out which models this job runs. The first time after a code change this can take up to a minute on a small server; it is remembered afterwards.' : 'Working out which models this job runs…'}</p>}</div>
  if (!data.ready || !laid) return <div className="panel" style={{ marginBottom: 16 }}><h2>{title}</h2><p className="hint">{data.message}</p></div>

  const sel = data.nodes?.find((n) => n.unique_id === picked) ?? null
  const counts = data.counts ?? {}
  const order = ['error', 'running', 'success', 'skipped', 'waiting', 'not_run', 'planned']
  return (
    <div className="panel" style={{ marginBottom: 16 }} data-testid="job-lineage">
      <div className="spread">
        <h2>{title} <span className="hint">({data.total} {data.total === 1 ? 'model' : 'models'})</span></h2>
        {loading && <span className="hint">updating…</span>}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', margin: '4px 0 10px' }}>
        {order.filter((k) => counts[k]).map((k) => (
          <span key={k} className="badge" style={{ background: COLORS[k].fill, border: `1px solid ${COLORS[k].stroke}` }} title={COLORS[k].label}>{counts[k]} {COLORS[k].label.split(' (')[0].toLowerCase()}</span>
        ))}
        {(data.steps?.length ?? 0) > 1 && (
          <select value={step ?? ''} onChange={(e) => setStep(e.target.value === '' ? null : Number(e.target.value))} aria-label="Show one step">
            <option value="">All steps</option>
            {data.steps!.map((s) => <option key={s.index} value={s.index}>Step {s.index + 1}: {s.command}{s.select ? ` -s ${s.select}` : ''} ({s.count})</option>)}
          </select>
        )}
      </div>
      {data.truncated && <div className="hint" style={{ marginBottom: 8 }}>This job covers {data.total} models. The graph shows the first {data.nodes?.length}.</div>}
      {!laid.shown.length ? <p className="hint">The selector matches no models right now.</p> : (
        <div style={{ overflow: 'auto', maxHeight: 460, border: '1px solid var(--line)', borderRadius: 8 }}>
          <svg width={laid.width} height={laid.height} role="img" aria-label="Lineage of the models in this job" style={{ display: 'block' }}>
            <defs>
              <marker id="jl-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#a9b8af" /></marker>
            </defs>
            {laid.edges.map((e) => {
              const a = laid.pos(e.source), b = laid.pos(e.target)
              const x1 = a.x + W / 2, y1 = a.y, x2 = b.x - W / 2 - 2, y2 = b.y
              return <path key={`${e.source}>${e.target}`} d={`M${x1},${y1} C${x1 + 35},${y1} ${x2 - 35},${y2} ${x2},${y2}`} fill="none" stroke="#b3c0b8" strokeWidth={1.2} markerEnd="url(#jl-arrow)" />
            })}
            {laid.shown.map((n) => {
              const p = laid.pos(n.unique_id)
              const c = COLORS[n.status] ?? COLORS.planned
              const failedTests = (n.tests?.fail ?? 0) > 0
              return (
                <g key={n.unique_id} transform={`translate(${p.x - W / 2},${p.y - H / 2})`} style={{ cursor: 'pointer' }} data-status={n.status} data-name={n.name} onClick={() => setPicked(n.unique_id)}>
                  <title>{`${n.name}: ${c.label}`}</title>
                  <rect width={W} height={H} rx={8} fill={c.fill} stroke={failedTests ? '#d4551a' : c.stroke} strokeWidth={picked === n.unique_id ? 3 : 1.5} strokeDasharray={n.status === 'planned' || n.status === 'waiting' || n.status === 'not_run' ? '4 3' : undefined} />
                  {n.status === 'running' && <rect width={W} height={H} rx={8} fill="none" stroke={c.stroke} strokeWidth={1.5} opacity={0.5}><animate attributeName="opacity" values="0.7;0.1;0.7" dur="1.6s" repeatCount="indefinite" /></rect>}
                  <text x={10} y={21} fontSize={12.5} fontWeight={600} fontFamily="ui-monospace, monospace" fill="#222">{n.name.length > 24 ? n.name.slice(0, 23) + '…' : n.name}</text>
                  <text x={10} y={38} fontSize={10.5} fill="#666">
                    {n.resource_type}{n.materialized && n.resource_type === 'model' ? ` · ${n.materialized}` : ''}
                    {n.seconds != null && (n.status === 'success' || n.status === 'error') ? ` · ${fmtSecs(n.seconds)}` : ''}{failedTests ? ` · ${n.tests!.fail} test${n.tests!.fail === 1 ? '' : 's'} failed` : ''}
                  </text>
                </g>
              )
            })}
          </svg>
        </div>
      )}
      {sel ? (
        <div style={{ marginTop: 10 }} data-testid="job-lineage-details">
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
            <b className="mono">{sel.name}</b>
            <span className="badge" style={{ background: (COLORS[sel.status] ?? COLORS.planned).fill }}>{(COLORS[sel.status] ?? COLORS.planned).label}</span>
            <Link to={`/p/${projectId}/catalog/${encodeURIComponent(sel.unique_id)}`}>Open in catalog</Link>
            {sel.run_id && <Link to={`/p/${projectId}/runs/${sel.run_id}`}>Log and results</Link>}
          </div>
          <div className="hint" style={{ marginTop: 4 }}>
            Runs in step {sel.steps.map((s) => s + 1).join(', ')}
            {sel.rows != null && sel.rows >= 0 ? ` · ${sel.rows} rows` : ''}
            {sel.tests ? ` · tests: ${sel.tests.pass} passed, ${sel.tests.fail} failed${sel.tests.warn ? `, ${sel.tests.warn} warned` : ''}` : ''}
          </div>
          {sel.message && sel.status === 'error' && <pre className="mono" style={{ fontSize: 12, whiteSpace: 'pre-wrap', margin: '6px 0 0' }}>{sel.message.slice(0, 600)}</pre>}
        </div>
      ) : <div className="hint" style={{ marginTop: 8 }}>Click a model for its details. Arrows point from a model to the ones built from it.</div>}
    </div>
  )
}
