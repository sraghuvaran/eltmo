import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api, qs } from '../api'
import { useSession } from './auth'
import { Empty, ErrorBox, fmtTime, useApi } from './common'
import { useFileEditing } from './editing'

export interface Col {
  name: string; type: string; kind: string; non_null: number; null_pct: number | null; distinct?: number; distinct_pct?: number | null
  min?: string | number | null; max?: string | number | null; mean?: number | null; stddev?: number | null; negatives?: number; zeros?: number
  min_len?: number; max_len?: number; avg_len?: number; empty?: number; true_pct?: number | null
  top?: { value: string; count: number; pct: number | null }[]; hist?: { lo: number; hi: number; count: number }[]
  flags?: string[]; extras_error?: string; masked?: boolean; pii_guess?: string; distinct_estimate?: boolean; top_estimate?: boolean
}
export interface Profile {
  id: number; unique_id: string; relation: string; environment: string; profiled_at: string; row_count: number | null
  sample_rows: number | null; sampled: boolean; elapsed: number; columns: Col[]; skipped_columns?: string[]
  mode?: string; details?: { watermark?: string | null; new_rows?: number; why_full?: string | null; full_at?: string | null }
}
interface Watermark { column: string | null; why: string; choice: string | null | undefined; candidates: string[]; mark: unknown; full_at: string | null; incremental: boolean; full_every_days: number }
interface History {
  latest: Profile | null
  trend: { id: number; at: string; rows: number | null; sampled: boolean }[]
  changes: { level: string; text: string }[]
}
interface Suggestion { test: string; column: string | null; args: Record<string, unknown>; reason: string; confidence: string; package: string | null; package_installed: boolean }
interface Suggestions { profiled: boolean; suggestions: Suggestion[]; existing: { name: string; test: string; column: string | null }[]; sampled?: boolean }
interface Monitor { test: string; label: string; text: string; column: string | null; args: Record<string, unknown>; needs_timestamp: boolean }
interface Monitors { installed: boolean; declared?: boolean; existing: { name: string; test: string; column: string | null }[]; available: Monitor[]; timestamp_column: string | null; profiled: boolean }

const CONF: Record<string, string> = { high: 'b-ok', medium: 'b-info', low: '' }
const n0 = (v: number | null | undefined) => (v == null ? '–' : v.toLocaleString())
const short = (v: unknown) => (v == null ? '–' : typeof v === 'number' ? (Math.abs(v) >= 1000 ? v.toLocaleString(undefined, { maximumFractionDigits: 2 }) : String(Math.round(v * 1000) / 1000)) : String(v).slice(0, 19).replace('T', ' '))

export function Spark({ values, w = 160, h = 36 }: { values: number[]; w?: number; h?: number }) {
  if (values.length < 2) return <span className="hint">needs two runs</span>
  const lo = Math.min(...values), hi = Math.max(...values), span = hi - lo || 1
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * (w - 4) + 2},${h - 3 - ((v - lo) / span) * (h - 6)}`).join(' ')
  return <svg width={w} height={h} role="img" aria-label="trend"><polyline points={pts} fill="none" stroke="var(--accent)" strokeWidth="2" /></svg>
}

function Hist({ hist }: { hist: NonNullable<Col['hist']> }) {
  const max = Math.max(1, ...hist.map((b) => b.count))
  return (
    <span style={{ display: 'inline-flex', alignItems: 'flex-end', gap: 1, height: 22 }}>
      {hist.map((b, i) => <span key={i} title={`${short(b.lo)} to ${short(b.hi)}: ${b.count.toLocaleString()}`} style={{ width: 7, height: `${Math.max(6, (b.count / max) * 100)}%`, background: 'var(--accent)', opacity: 0.75 }} />)}
    </span>
  )
}

function ColumnRow({ c }: { c: Col }) {
  const range = c.masked ? 'hidden' : c.min != null ? `${short(c.min)} → ${short(c.max)}` : c.min_len != null ? `length ${c.min_len}–${c.max_len}` : c.true_pct != null ? `${c.true_pct}% true` : '–'
  return (
    <tr>
      <td className="mono"><b>{c.name}</b><div className="hint">{c.type}</div>{c.masked && <span className="badge b-warn" title="Values are hidden: this column is tagged sensitive">masked</span>}{!c.masked && c.pii_guess && <span className="badge b-info" title="The name looks sensitive. Tag it in Governance.">looks like {c.pii_guess}</span>}</td>
      <td style={{ minWidth: 110 }}>
        <span className="meter" title={`${c.null_pct ?? 0}% null`}><span style={{ width: `${100 - (c.null_pct ?? 0)}%` }} /></span>
        <div className="hint">{c.null_pct == null ? '–' : `${c.null_pct}% null`}</div>
      </td>
      <td>{c.distinct_estimate ? '≈' : ''}{n0(c.distinct)}<div className="hint">{c.distinct_pct == null ? '' : `${c.distinct_pct}% of values`}</div></td>
      <td className="mono" style={{ fontSize: 12 }}>{range}{c.mean != null && <div className="hint">mean {short(c.mean)}</div>}</td>
      <td style={{ fontSize: 12 }}>
        {c.hist ? <Hist hist={c.hist} /> : c.top?.slice(0, 3).map((t) => <div key={t.value}><span className="mono">{t.value}</span> <span className="hint">{t.pct}%</span></div>)}
      </td>
      <td>{(c.flags ?? []).map((f) => <span key={f} className={'badge ' + (f === 'all null' ? 'b-bad' : 'b-info')} style={{ marginRight: 4 }}>{f}</span>)}</td>
    </tr>
  )
}

/** The Profile tab of a catalog node: profile, history, suggested tests and Elementary monitors. */
export default function ProfilePanel({ projectId, uid }: { projectId: string; uid: string }) {
  const base = `/api/projects/${projectId}`
  const canProfile = useSession().can('developer')
  const { canEdit } = useFileEditing() // tests and monitors are written into the project's YAML
  const hist = useApi<History>(`${base}/profiling/node${qs({ uid })}`)
  const sug = useApi<Suggestions>(`${base}/dataquality/suggestions${qs({ uid })}`)
  const mon = useApi<Monitors>(`${base}/dataquality/monitors${qs({ uid })}`)
  const wm = useApi<Watermark>(`${base}/profiling/watermark${qs({ uid })}`)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [picked, setPicked] = useState<Record<string, boolean>>({})
  const [result, setResult] = useState<string | null>(null)

  const run = async (full = false) => {
    setBusy(true); setErr(null)
    try {
      await api.post(`${base}/profiling/run`, { uids: [uid], full })
      hist.reload(); sug.reload(); mon.reload(); wm.reload()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const pickWatermark = async (value: string) => {
    setErr(null)
    // "auto" lets Eltmo choose, "" always profiles every row, anything else is a column
    try { await api.put(`${base}/profiling/settings`, { watermarks: { [uid]: value === 'auto' ? null : value } }); wm.reload() } catch (e) { setErr((e as Error).message) }
  }
  const add = async (items: { test: string; column: string | null; args: Record<string, unknown>; package?: string | null }[]) => {
    setErr(null); setResult(null)
    try {
      const res = await api.post<{ file: string; added: unknown[]; skipped: { test: string }[] }>(`${base}/dataquality/tests`, { uid, items })
      setResult(`${res.added.length} added to ${res.file}${res.skipped.length ? `, ${res.skipped.length} already there` : ''}. Review and commit it from Git.`)
      setPicked({}); sug.reload(); mon.reload()
    } catch (e) { setErr((e as Error).message) }
  }
  const p = hist.data?.latest
  const key = (s: Suggestion) => `${s.test}:${s.column ?? ''}`
  const chosen = (sug.data?.suggestions ?? []).filter((s) => picked[key(s)])

  return (
    <div className="stack">
      <div className="spread">
        <div>
          {p ? (
            <>
              <b>{n0(p.row_count)}</b> rows · {p.columns.length} columns · profiled {fmtTime(p.profiled_at)} in {p.elapsed}s
              {p.sampled && <span className="badge b-warn" style={{ marginLeft: 8 }} title="Big table: rates and distinct counts come from a sample">sample of {n0(p.sample_rows)} rows</span>}
              <div className="hint">{p.environment} · {p.relation} · {p.mode === 'incremental' ? `read only ${n0(p.details?.new_rows)} new rows (by ${p.details?.watermark})` : p.mode === 'unchanged' ? `no new rows since the last profile (by ${p.details?.watermark})` : `read every row${p.details?.why_full ? `: ${p.details.why_full}` : ''}`}</div>
            </>
          ) : <span className="hint">Not profiled yet.</span>}
        </div>
        <div className="row">
          {hist.data && hist.data.trend.length > 1 && <Spark values={hist.data.trend.map((t) => t.rows ?? 0)} />}
          {canProfile && p && wm.data?.column && <button disabled={busy} onClick={() => run(true)} title="Read every row again instead of only the new ones">Full profile</button>}
          {canProfile && <button className="primary" disabled={busy} onClick={() => run()}>{busy ? 'Profiling…' : p ? 'Profile again' : 'Profile now'}</button>}
        </div>
      </div>
      <ErrorBox error={err ?? hist.error} />
      {wm.data && (
        <div className="row hint" style={{ flexWrap: 'wrap', gap: 8 }}>
          <span>New rows by</span>
          <select disabled={!canProfile} value={wm.data.choice == null ? 'auto' : wm.data.choice} onChange={(e) => pickWatermark(e.target.value)} aria-label="Column that tells new rows apart">
            <option value="auto">Automatic{wm.data.choice == null && wm.data.column ? ` (${wm.data.column})` : ''}</option>
            <option value="">Always profile every row</option>
            {wm.data.candidates.map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <span>{wm.data.column ? `Profiles after the first read only rows with a newer ${wm.data.column}; a full profile runs every ${wm.data.full_every_days || '∞'} days or when rows were changed or deleted.` : wm.data.why}</span>
        </div>
      )}
      {result && <div className="notice">{result} <Link to={`/p/${projectId}/develop`}>Open Develop</Link></div>}
      {hist.data?.changes.map((c, i) => <div key={i} className={'notice ' + (c.level === 'bad' ? 'error' : '')}>{c.text}</div>)}
      {p && (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Column</th><th>Filled</th><th>Distinct</th><th>Range</th><th>Values</th><th></th></tr></thead>
            <tbody>{p.columns.map((c) => <ColumnRow key={c.name} c={c} />)}</tbody>
          </table>
          {!!p.skipped_columns?.length && <div className="hint" style={{ padding: 8 }}>{p.skipped_columns.length} more columns were skipped (the profile covers the first columns only).</div>}
        </div>
      )}

      {sug.data?.profiled && (
        <div className="panel">
          <div className="spread">
            <h2>Suggested tests</h2>
            {canEdit && <button disabled={!chosen.length} onClick={() => add(chosen.map((s) => ({ test: s.test, column: s.column, args: s.args, package: s.package })))}>Add {chosen.length || ''} to YAML</button>}
          </div>
          {!sug.data.suggestions.length && <Empty>Nothing to suggest: the obvious tests are already there.</Empty>}
          {sug.data.suggestions.map((s) => (
            <label key={key(s)} className="row" style={{ padding: '4px 0' }}>
              <input type="checkbox" disabled={!canEdit} checked={!!picked[key(s)]} onChange={(e) => setPicked({ ...picked, [key(s)]: e.target.checked })} />
              <span className="mono"><b>{s.test}</b>{s.column ? ` on ${s.column}` : ''}</span>
              <span className={'badge ' + CONF[s.confidence]}>{s.confidence}</span>
              <span className="hint">{s.reason}{s.package && !s.package_installed ? ` (needs the ${s.package} package)` : ''}</span>
            </label>
          ))}
          {!!sug.data.existing.length && <div className="hint" style={{ marginTop: 6 }}>Already tested: {sug.data.existing.map((t) => t.test + (t.column ? `(${t.column})` : '')).join(', ')}</div>}
        </div>
      )}

      {mon.data && (
        <div className="panel">
          <h2>Anomaly monitors <span className="hint">(Elementary)</span></h2>
          {!mon.data.installed && (mon.data.declared
            ? <div className="notice">Elementary is in packages.yml, but this project's last build did not load it. Run <span className="mono">dbt deps</span>, then build or parse the project, and the monitors appear here.</div>
            : <div className="notice">The Elementary package is not in this project. Add it from the Packages page, then enable monitors here.</div>)}
          {mon.data.existing.map((t) => <div key={t.name}><span className="badge b-ok">on</span> <span className="mono">{t.test}{t.column ? ` (${t.column})` : ''}</span></div>)}
          {mon.data.available.slice(0, 12).map((m) => (
            <div key={m.test + m.column} className="spread" style={{ padding: '3px 0' }}>
              <span><b>{m.label}</b>{m.column ? <> <span className="mono">{m.column}</span></> : ''} <span className="hint">{m.text}{m.needs_timestamp ? ' (needs a timestamp column)' : ''}</span></span>
              {canEdit && <button disabled={m.needs_timestamp} onClick={() => add([{ test: m.test, column: m.column, args: m.args }])}>Enable</button>}
            </div>
          ))}
          {!mon.data.profiled && <div className="hint">Profile the model first so monitors can pick a timestamp column.</div>}
        </div>
      )}
    </div>
  )
}
