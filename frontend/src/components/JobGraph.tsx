import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { Failure, Job, JobRun, JobStep, RunSummary } from '../api'
import { Status, fmtSecs, fmtTime } from './common'
import { FailureBox } from './FailureBox'

type StepRun = RunSummary & { failure?: Failure | null }
interface GraphNode {
  key: string
  label: string
  detail: string
  step: JobStep | null // null: the automatic package install
  runs: StepRun[] // every attempt of this step, oldest first
}

const COLORS: Record<string, { fill: string; stroke: string }> = {
  success: { fill: '#cfebdb', stroke: '#2e8b57' },
  error: { fill: '#ffe7d8', stroke: '#d4551a' },
  failed: { fill: '#ffe7d8', stroke: '#d4551a' },
  running: { fill: '#ebe4fc', stroke: '#7c5fd0' },
  queued: { fill: '#eef2ee', stroke: '#84918a' },
  cancelled: { fill: '#fbeecb', stroke: '#c98a1a' },
  skipped: { fill: '#f4f6f3', stroke: '#b3c0b8' },
  waiting: { fill: '#ffffff', stroke: '#c5d0c9' },
}

const stepLabel = (s: JobStep) => (s.command === 'dlt' ? `dlt ${s.pipeline ?? ''}` : `dbt ${s.command}`)
const stepDetail = (s: JobStep) => [s.select && `-s ${s.select}`, s.exclude && `--exclude ${s.exclude}`, s.full_refresh && '--full-refresh'].filter(Boolean).join(' ')
const matches = (s: JobStep, r: StepRun) => (s.command === 'dlt' ? r.command.startsWith('dlt ') && (!s.pipeline || r.command.includes(s.pipeline)) : r.command.startsWith(`dbt ${s.command}`))

/** The job's steps as a graph: steps run left to right; steps that run side by side share a column. */
function build(job: Job, runs: StepRun[], autoDeps: boolean): GraphNode[][] {
  const columns: GraphNode[][] = []
  const all: GraphNode[] = []
  if (autoDeps) {
    const n: GraphNode = { key: 'deps', label: 'dbt deps', detail: 'packages changed: installed first', step: null, runs: [] }
    columns.push([n])
  }
  job.steps.forEach((s, i) => {
    const n: GraphNode = { key: String(i), label: stepLabel(s), detail: stepDetail(s), step: s, runs: [] }
    all.push(n)
    if (s.parallel && i > 0 && columns.length) columns[columns.length - 1].push(n)
    else columns.push([n])
  })
  // runs arrive in start order; a retry starts again from the first step
  let rest = runs
  if (autoDeps && rest.length && rest[0].command.startsWith('dbt deps')) {
    columns[0][0].runs.push(rest[0])
    rest = rest.slice(1)
  }
  let at = 0
  for (const r of rest) {
    let i = all.findIndex((n, j) => j >= at && n.step && matches(n.step, r))
    if (i < 0) i = all.findIndex((n) => n.step && matches(n.step, r))
    if (i < 0) continue
    all[i].runs.push(r)
    at = i + 1
  }
  return columns
}

const W = 190, H = 54, GX = 60, GY = 18

export function JobGraph({ job, jr, projectId, autoDeps }: { job: Job; jr: JobRun; projectId: string; autoDeps: boolean }) {
  const columns = build(job, jr.steps ?? [], autoDeps)
  const [picked, setPicked] = useState<string | null>(null)
  const active = ['queued', 'running'].includes(jr.status)
  const tallest = Math.max(1, ...columns.map((c) => c.length))
  const width = columns.length * W + (columns.length - 1) * GX + 20
  const height = tallest * H + (tallest - 1) * GY + 20
  const pos = (ci: number, ri: number, count: number) => ({
    x: 10 + ci * (W + GX),
    y: 10 + ri * (H + GY) + ((tallest - count) * (H + GY)) / 2,
  })
  const stateOf = (n: GraphNode) => {
    const last = n.runs[n.runs.length - 1]
    if (last) return last.status
    return active ? 'waiting' : jr.status === 'success' ? 'skipped' : 'waiting'
  }
  const flat = columns.flat()
  const sel = flat.find((n) => n.key === picked) ?? flat.find((n) => ['error', 'failed', 'running'].includes(stateOf(n))) ?? null
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h2>Graph</h2>
      <div style={{ overflowX: 'auto' }}>
        <svg width={width} height={height} role="img" aria-label="Job steps graph" style={{ display: 'block' }}>
          <defs>
            <marker id="jg-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M0,0 L10,5 L0,10 z" fill="#a9b8af" />
            </marker>
          </defs>
          {columns.slice(1).map((col, ci) => col.map((to, ti) => columns[ci].map((from, fi) => {
            const a = pos(ci, fi, columns[ci].length), b = pos(ci + 1, ti, col.length)
            const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x - 2, y2 = b.y + H / 2
            return <path key={`${from.key}-${to.key}`} d={`M${x1},${y1} C${x1 + GX / 2},${y1} ${x2 - GX / 2},${y2} ${x2},${y2}`} fill="none" stroke="#a9b8af" strokeWidth={1.4} markerEnd="url(#jg-arrow)" />
          })))}
          {columns.map((col, ci) => col.map((n, ri) => {
            const p = pos(ci, ri, col.length)
            const state = stateOf(n)
            const c = COLORS[state] ?? COLORS.waiting
            const last = n.runs[n.runs.length - 1]
            const chosen = sel?.key === n.key
            return (
              <g key={n.key} transform={`translate(${p.x},${p.y})`} style={{ cursor: 'pointer' }} onClick={() => setPicked(n.key)} data-state={state}>
                <title>{`${n.label} ${n.detail}: ${state}`}</title>
                <rect width={W} height={H} rx={8} fill={c.fill} stroke={c.stroke} strokeWidth={chosen ? 3 : 1.5} strokeDasharray={state === 'waiting' ? '4 3' : undefined} />
                {state === 'running' && <rect width={W} height={H} rx={8} fill="none" stroke={c.stroke} strokeWidth={1.5} opacity={0.5}><animate attributeName="opacity" values="0.6;0.1;0.6" dur="1.6s" repeatCount="indefinite" /></rect>}
                <text x={12} y={22} fontSize={13} fontWeight={600} fontFamily="ui-monospace, monospace" fill="#222">{n.label.length > 22 ? n.label.slice(0, 21) + '…' : n.label}</text>
                <text x={12} y={41} fontSize={11} fill="#666">
                  {state}{last?.elapsed != null ? ` · ${fmtSecs(last.elapsed)}` : ''}{n.runs.length > 1 ? ` · ${n.runs.length} tries` : ''}
                </text>
              </g>
            )
          }))}
        </svg>
      </div>
      {sel && <StepDetails node={sel} state={stateOf(sel)} projectId={projectId} />}
      {!sel && <div className="hint" style={{ marginTop: 8 }}>Click a step for its details.</div>}
    </div>
  )
}

function StepDetails({ node, state, projectId }: { node: GraphNode; state: string; projectId: string }) {
  const last = node.runs[node.runs.length - 1]
  return (
    <div style={{ marginTop: 12, borderTop: '1px solid var(--line)', paddingTop: 12 }} data-testid="step-details">
      <div style={{ display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }}>
        <Status value={state} />
        <b className="mono">{node.label}</b>
        {node.detail && <span className="mono hint">{node.detail}</span>}
        {node.step?.on_failure === 'continue' && <span className="badge">keeps going on failure</span>}
        {node.step?.parallel && <span className="badge">runs alongside the step before</span>}
      </div>
      {last ? (
        <div className="grid g4" style={{ marginTop: 10 }}>
          <div><div className="hint">Started</div>{fmtTime(last.started_at)}</div>
          <div><div className="hint">Duration</div>{fmtSecs(last.elapsed)}</div>
          <div><div className="hint">Results</div>{last.passed} passed · {last.failed} failed{last.warned ? ` · ${last.warned} warned` : ''}{last.skipped ? ` · ${last.skipped} skipped` : ''}</div>
          <div><div className="hint">Tries</div>{node.runs.length}</div>
        </div>
      ) : <div className="hint" style={{ marginTop: 8 }}>{state === 'waiting' ? 'Not started yet.' : 'Did not run.'}</div>}
      {last && <div style={{ marginTop: 8 }} className="mono hint">{last.command}</div>}
      {node.runs.length > 0 && (
        <div style={{ marginTop: 8, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
          {node.runs.map((r, i) => (
            <Link key={r.id} to={`/p/${projectId}/runs/${r.id}`}>
              {node.runs.length > 1 ? `Try ${i + 1}: ` : ''}{['running', 'queued'].includes(r.status) ? 'Live log' : 'Log and results'}
            </Link>
          ))}
        </div>
      )}
      {last?.failure && <div style={{ marginTop: 8 }}><FailureBox failure={last.failure} projectId={projectId} runId={last.id} /></div>}
    </div>
  )
}
