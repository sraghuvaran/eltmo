import { Fragment, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../components/auth'
import { EntityHealthOverview } from '../components/EntityHealth'
import { Empty, ErrorBox, NeedsArtifacts, fmtSecs, useApi, Pending } from '../components/common'

type Grade = 'A' | 'B' | 'C' | 'D' | 'F'
interface Card {
  unique_id: string; name: string; path: string; materialized: string; owner: string | null; score: number; grade: Grade
  parts: Record<'documentation' | 'tests' | 'reliability' | 'freshness' | 'ownership', number>
  success_rate: number | null; last_built: string | null; tests: number; issues: { area: string; text: string }[]
}
interface Scorecards { built: boolean; days: number; score: number; grade: Grade; grades: Record<Grade, number>; issues_by_area: Record<string, number>; unowned?: string[]; owners: { owner: string; models: number; score: number }[]; models: Card[] }
interface Rec { kind: string; unique_id: string; name: string; title: string; detail: string; action: string; impact_seconds: number; monthly_saving: number | null }
interface Advice { built: boolean; days: number; currency: string; recommendations: Rec[]; slowest: { unique_id: string; name: string; resource_type: string; materialized: string; median_seconds: number; runs: number }[] }
interface Cost {
  days: number; settings: { per_hour: number; per_tib: number; currency: string }; priced: boolean; total: number; warehouse_hours: number
  bytes_billed: number; monthly_estimate: number; by_source: { jobs: number; development: number }
  daily: { day: string; cost: number; seconds: number }[]
  top: { unique_id: string; name: string; resource_type: string; cost: number; seconds: number; runs: number; share: number }[]
}

const MAX = { documentation: 20, tests: 25, reliability: 25, freshness: 15, ownership: 15 }
const GRADE: Record<Grade, string> = { A: 'b-ok', B: 'b-ok', C: 'b-warn', D: 'b-bad', F: 'b-bad' }
const KIND: Record<string, string> = { incremental: 'Incremental', regression: 'Slower', materialize: 'Materialize', slow_test: 'Slow test', unused: 'Unused' }
const money = (v: number, cur: string) => new Intl.NumberFormat(undefined, { style: 'currency', currency: cur, maximumFractionDigits: v < 10 ? 2 : 0 }).format(v)
const hours = (s: number) => (s >= 3600 ? `${(s / 3600).toFixed(1)} h` : s >= 60 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`)

function Meter({ value, max }: { value: number; max: number }) {
  return (
    <span className="meter" title={`${value} of ${max}`}>
      <span style={{ width: `${(100 * value) / max}%` }} />
    </span>
  )
}

function Scorecard({ projectId, days }: { projectId: string; days: number }) {
  const { data, error } = useApi<Scorecards>(`/api/projects/${projectId}/scorecards?days=${days}`, [days])
  const [filter, setFilter] = useState('')
  const [grade, setGrade] = useState<Grade | ''>('')
  const [open, setOpen] = useState<string | null>(null)
  if (!data) return <Pending error={error} />
  if (!data.built) return <NeedsArtifacts projectId={Number(projectId)} />
  const rows = data.models.filter((m) => (!grade || m.grade === grade) && (!filter || m.name.includes(filter) || (m.owner ?? '').includes(filter)))
  return (
    <>
      <div className="grid g3" style={{ marginBottom: 16 }}>
        <div className="panel stat">
          <div className="v"><span className={'badge grade ' + GRADE[data.grade]}>{data.grade}</span> {data.score}<span className="hint"> / 100</span></div>
          <div className="l">Average health of {data.models.length} models</div>
        </div>
        <div className="panel stat">
          <div className="row" style={{ gap: 6 }}>
            {(Object.keys(data.grades) as Grade[]).map((g) => (
              <button key={g} className={'ghost' + (grade === g ? ' on' : '')} onClick={() => setGrade(grade === g ? '' : g)} title={`Show grade ${g} only`}>
                <span className={'badge grade ' + GRADE[g]}>{g}</span> {data.grades[g]}
              </button>
            ))}
          </div>
          <div className="l">Models by grade (click to filter)</div>
        </div>
        <div className="panel stat">
          <div className="hint" style={{ lineHeight: 1.7 }}>
            {Object.entries(data.issues_by_area).sort((a, b) => b[1] - a[1]).map(([a, n]) => <div key={a}><b>{n}</b> {a} issue{n === 1 ? '' : 's'}</div>)}
          </div>
          <div className="l">What brings scores down</div>
        </div>
      </div>
      <div className="grid" style={{ gridTemplateColumns: 'minmax(0, 3fr) minmax(220px, 1fr)', alignItems: 'start' }}>
        <div className="panel">
          <div className="spread" style={{ marginBottom: 8 }}>
            <h2>Models, lowest score first</h2>
            <input placeholder="Filter by model or owner" value={filter} onChange={(e) => setFilter(e.target.value)} style={{ width: 240 }} />
          </div>
          <table>
            <thead><tr><th>Model</th><th>Score</th><th title="Documentation, out of 20">Docs</th><th title="Tests, out of 25">Tests</th><th title="Successful builds and tests, out of 25">Reliability</th><th title="Built recently, out of 15">Fresh</th><th title="Has an owner, out of 15">Owner</th></tr></thead>
            <tbody>
              {rows.slice(0, 200).map((m) => (
                <Fragment key={m.unique_id}>
                  <tr onClick={() => setOpen(open === m.unique_id ? null : m.unique_id)} style={{ cursor: 'pointer' }}>
                    <td><Link to={`/p/${projectId}/catalog/${encodeURIComponent(m.unique_id)}`} onClick={(e) => e.stopPropagation()}><b>{m.name}</b></Link><div className="hint">{m.materialized}{m.owner ? ` · ${m.owner}` : ''}</div></td>
                    <td style={{ whiteSpace: 'nowrap' }}><span className={'badge grade ' + GRADE[m.grade]}>{m.grade}</span> {m.score}</td>
                    {(Object.keys(MAX) as (keyof typeof MAX)[]).map((k) => <td key={k}><Meter value={m.parts[k]} max={MAX[k]} /></td>)}
                  </tr>
                  {open === m.unique_id && (
                    <tr>
                      <td colSpan={7} style={{ background: 'var(--bg)' }}>
                        {m.issues.length ? m.issues.map((i, n) => <div key={n}><span className="badge">{i.area}</span> {i.text}</div>) : 'Nothing to fix.'}
                        <div className="hint" style={{ marginTop: 4 }}>
                          {m.tests} test{m.tests === 1 ? '' : 's'} · {m.success_rate == null ? 'not built in this window' : `${m.success_rate}% of builds and tests succeeded`}
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
          {!rows.length && <Empty>No models match.</Empty>}
        </div>
        <div className="panel">
          <h2>By owner</h2>
          <table>
            <tbody>
              {data.owners.map((o) => (
                <tr key={o.owner}><td>{o.owner}<div className="hint">{o.models} model{o.models === 1 ? '' : 's'}</div></td><td style={{ textAlign: 'right' }}>{o.score}</td></tr>
              ))}
            </tbody>
          </table>
          <p className="hint">Owner is the model's group, or <span className="mono">meta.owner</span>.</p>
        </div>
      </div>
    </>
  )
}

function Advisor({ projectId, days }: { projectId: string; days: number }) {
  const { data, error } = useApi<Advice>(`/api/projects/${projectId}/advisor?days=${days}`, [days])
  if (!data) return <Pending error={error} />
  if (!data.built) return <NeedsArtifacts projectId={Number(projectId)} />
  return (
    <div className="grid" style={{ gridTemplateColumns: 'minmax(0, 3fr) minmax(240px, 1fr)', alignItems: 'start' }}>
      <div className="stack">
        {!data.recommendations.length && (
          <div className="panel empty">
            No recommendations: in the last {data.days} days no table took a minute or more, nothing got 50% slower, and every slow table is used downstream.
          </div>
        )}
        {data.recommendations.map((r, i) => (
          <div key={i} className="panel">
            <div className="spread">
              <div className="row">
                <span className="badge b-info">{KIND[r.kind] ?? r.kind}</span>
                <b>{r.title}:</b>
                <Link to={`/p/${projectId}/catalog/${encodeURIComponent(r.unique_id)}`} className="mono">{r.name}</Link>
              </div>
              <span className="hint" style={{ whiteSpace: 'nowrap' }}>
                {r.monthly_saving ? <>saves about <b>{money(r.monthly_saving, data.currency)}</b> a month</> : r.impact_seconds ? <>about {hours(r.impact_seconds)} of warehouse time a month</> : null}
              </span>
            </div>
            <div style={{ marginTop: 6 }}>{r.detail}</div>
            <div className="hint" style={{ marginTop: 4 }}>{r.action}</div>
          </div>
        ))}
      </div>
      <div className="panel">
        <h2>Slowest</h2>
        <table>
          <tbody>
            {data.slowest.map((s) => (
              <tr key={s.unique_id}>
                <td><span className="mono">{s.name}</span><div className="hint">{s.materialized ?? s.resource_type} · {s.runs} runs</div></td>
                <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>{fmtSecs(s.median_seconds)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="hint">Median time per run in the last {data.days} days.</p>
      </div>
    </div>
  )
}

function DailyChart({ daily, priced, currency }: { daily: Cost['daily']; priced: boolean; currency: string }) {
  const [hover, setHover] = useState<number | null>(null)
  const value = (d: Cost['daily'][number]) => (priced ? d.cost : d.seconds / 3600)
  const max = Math.max(...daily.map(value), priced ? 0.01 : 0.01)
  const W = 720, H = 180, pad = { l: 48, r: 8, t: 10, b: 22 }
  const bw = (W - pad.l - pad.r) / daily.length
  const y = (v: number) => pad.t + (H - pad.t - pad.b) * (1 - v / max)
  const fmt = (v: number) => (priced ? money(v, currency) : `${v.toFixed(v < 1 ? 2 : 1)} h`)
  const ticks = [0, max / 2, max]
  const h = hover != null ? daily[hover] : null
  return (
    <div style={{ position: 'relative' }}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`Daily ${priced ? 'cost' : 'warehouse time'}`} onMouseLeave={() => setHover(null)}>
        {ticks.map((t, i) => (
          <g key={i}>
            <line x1={pad.l} x2={W - pad.r} y1={y(t)} y2={y(t)} stroke="var(--line)" strokeWidth={1} />
            <text x={pad.l - 6} y={y(t) + 4} textAnchor="end" fontSize={10} fill="var(--muted)">{fmt(t)}</text>
          </g>
        ))}
        {daily.map((d, i) => {
          const v = value(d)
          const top = y(v), x = pad.l + i * bw + 1, w = Math.max(2, bw - 2), hgt = H - pad.b - top
          const r = Math.min(4, w / 2, hgt)
          return (
            <g key={d.day} onMouseEnter={() => setHover(i)}>
              <rect x={pad.l + i * bw} y={pad.t} width={bw} height={H - pad.t - pad.b} fill="transparent" />
              {v > 0 && (
                <path d={`M${x},${H - pad.b} V${top + r} Q${x},${top} ${x + r},${top} H${x + w - r} Q${x + w},${top} ${x + w},${top + r} V${H - pad.b} Z`}
                  fill="var(--accent)" opacity={hover == null || hover === i ? 1 : 0.55} />
              )}
            </g>
          )
        })}
        {[0, Math.floor(daily.length / 2), daily.length - 1].map((i) => (
          <text key={i} x={pad.l + i * bw + bw / 2} y={H - 6} textAnchor="middle" fontSize={10} fill="var(--muted)">{daily[i]?.day.slice(5)}</text>
        ))}
      </svg>
      {h && (
        <div className="chart-tip" style={{ left: `${((pad.l + (hover! + 0.5) * bw) / W) * 100}%`, transform: hover! > daily.length * 0.7 ? 'translateX(-100%)' : hover! < daily.length * 0.3 ? 'none' : 'translateX(-50%)' }}>
          <b>{h.day}</b><br />{priced && <>{money(h.cost, currency)} · </>}{hours(h.seconds)} warehouse time
        </div>
      )}
    </div>
  )
}

function CostView({ projectId, days }: { projectId: string; days: number }) {
  const { canProject } = useSession()
  const { data, error, reload } = useApi<Cost>(`/api/projects/${projectId}/cost?days=${days}`, [days])
  const [edit, setEdit] = useState<{ per_hour: string; per_tib: string; currency: string } | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (!data) return <Pending error={error} />
  const cur = data.settings.currency
  const save = async () => {
    setErr(null)
    try {
      await api.put(`/api/projects/${projectId}/cost/settings`, { per_hour: Number(edit!.per_hour), per_tib: Number(edit!.per_tib), currency: edit!.currency })
      setEdit(null)
      reload()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <>
      <div className="grid g3" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{data.priced ? money(data.total, cur) : '–'}</div><div className="l">{data.priced ? `in the last ${data.days} days · about ${money(data.monthly_estimate, cur)} a month at this rate` : 'Set a rate below to see cost'}</div></div>
        <div className="panel stat"><div className="v">{data.warehouse_hours} h</div><div className="l">warehouse time building models and running tests</div></div>
        <div className="panel stat">
          <div className="v" style={{ fontSize: 18 }}>{data.priced ? <>{money(data.by_source.jobs, cur)} jobs · {money(data.by_source.development, cur)} dev</> : '–'}</div>
          <div className="l">Scheduled jobs and environments, versus development runs</div>
        </div>
      </div>
      <div className="panel" style={{ marginBottom: 16 }}>
        <h2>{data.priced ? 'Cost' : 'Warehouse time'} per day</h2>
        <DailyChart daily={data.daily} priced={data.priced} currency={cur} />
      </div>
      <div className="grid" style={{ gridTemplateColumns: 'minmax(0, 3fr) minmax(260px, 1fr)', alignItems: 'start' }}>
        <div className="panel">
          <h2>Most expensive models and tests</h2>
          <table>
            <thead><tr><th>Node</th><th>Runs</th><th>Warehouse time</th>{data.priced && <th>Cost</th>}<th>Share</th></tr></thead>
            <tbody>
              {data.top.map((t) => (
                <tr key={t.unique_id}>
                  <td><Link className="mono" to={`/p/${projectId}/catalog/${encodeURIComponent(t.unique_id)}`}>{t.name}</Link> <span className="hint">{t.resource_type}</span></td>
                  <td>{t.runs}</td><td>{hours(t.seconds)}</td>{data.priced && <td>{money(t.cost, cur)}</td>}
                  <td style={{ width: 140 }}><span className="meter" title={`${t.share}%`}><span style={{ width: `${t.share}%` }} /></span> {t.share}%</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!data.top.length && <Empty>No runs in this window.</Empty>}
        </div>
        <div className="panel">
          <h2>How cost is worked out</h2>
          <ErrorBox error={err} />
          {edit ? (
            <>
              <div className="field"><label>Warehouse cost per hour of run time</label><input type="number" min={0} step="0.01" value={edit.per_hour} onChange={(e) => setEdit({ ...edit, per_hour: e.target.value })} />
                <div className="hint">E.g. a Snowflake Medium warehouse: 4 credits an hour × your credit price. Postgres, Redshift or DuckDB: your instance's hourly price.</div></div>
              <div className="field"><label>BigQuery price per TiB billed</label><input type="number" min={0} step="0.01" value={edit.per_tib} onChange={(e) => setEdit({ ...edit, per_tib: e.target.value })} /></div>
              <div className="field"><label>Currency</label><input value={edit.currency} maxLength={3} onChange={(e) => setEdit({ ...edit, currency: e.target.value })} /></div>
              <div className="row"><button className="primary" onClick={save}>Save</button><button className="ghost" onClick={() => setEdit(null)}>Cancel</button></div>
            </>
          ) : (
            <>
              <p className="hint">
                BigQuery runs are priced by the bytes they were billed for, at <b>{money(data.settings.per_tib, cur)}</b> per TiB.
                Other warehouses are priced by run time at <b>{data.settings.per_hour ? money(data.settings.per_hour, cur) : 'no rate yet'}</b> per hour.
                Run time is time dbt spent on each model and test, so a shared or always-on warehouse costs more than this shows.
              </p>
              {canProject('admin') && <button onClick={() => setEdit({ per_hour: String(data.settings.per_hour), per_tib: String(data.settings.per_tib), currency: cur })}>Change rates</button>}
            </>
          )}
        </div>
      </div>
    </>
  )
}

export default function Health() {
  const { projectId } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') ?? 'entities'
  const days = Number(params.get('days') ?? 30)
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); p.set(k, v); setParams(p, { replace: true }) }
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Health and cost</h1>
          <div className="sub">Whether each entity can be trusted right now, how well each model is documented and tested, what to speed up, and what runs cost.</div>
        </div>
        <select aria-label="Window" value={days} onChange={(e) => set('days', e.target.value)}>
          {[7, 30, 90].map((d) => <option key={d} value={d}>Last {d} days</option>)}
        </select>
      </div>
      <div className="tabs">
        {[['entities', 'Data health'], ['scores', 'Scorecards'], ['advisor', 'Performance advisor'], ['cost', 'Cost']].map(([k, l]) => (
          <button key={k} className={tab === k ? 'on' : ''} onClick={() => set('tab', k)}>{l}</button>
        ))}
      </div>
      {tab === 'entities' && <EntityHealthOverview projectId={projectId!} />}
      {tab === 'scores' && <Scorecard projectId={projectId!} days={days} />}
      {tab === 'advisor' && <Advisor projectId={projectId!} days={days} />}
      {tab === 'cost' && <CostView projectId={projectId!} days={days} />}
    </>
  )
}
