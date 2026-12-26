import { Fragment, useEffect, useState } from 'react'
import { api } from '../api'

interface Stats { non_null?: number; null_pct?: number | null; distinct?: number; min?: unknown; max?: unknown; mean?: number | null }
interface Col {
  name: string; type: string; kind?: string; prod: Stats; dev: Stats; changed: string[]
  prod_top?: [unknown, number][] | null; dev_top?: [unknown, number][] | null; top_changed?: boolean
}
interface Values {
  skipped?: boolean; note?: string | null; added?: number; removed?: number; changed?: number; truncated?: boolean
  changed_by_column?: Record<string, number>; compared?: number
  samples?: { key: unknown; changes: { column: string; prod: unknown; dev: unknown }[] }[]
  added_keys?: unknown[]; removed_keys?: unknown[]
}
export interface Compared {
  name: string; environment: string; new_model?: boolean; note?: string; mode?: 'sql' | 'fetch'
  dev_relation?: string; prod_relation?: string; rows?: { prod: number; dev: number }
  schema?: { name: string; prod_type: string | null; dev_type: string | null; status: string }[]
  profile?: Col[]; values?: Values; key?: string; key_candidates?: string[]; masked?: string[]; columns_truncated?: boolean
}

const n = (v: number | null | undefined) => (v === null || v === undefined ? '–' : v.toLocaleString())
const show = (v: unknown) => (v === null || v === undefined ? '–' : typeof v === 'number' ? (Number.isInteger(v) ? v.toLocaleString() : String(Math.round(v * 1e4) / 1e4)) : String(v))
const delta = (a: number, b: number) => (b === a ? 'same' : `${b > a ? '+' : ''}${(b - a).toLocaleString()}`)

/** Row, column and value differences between the model built in the workspace and the same model in Production. */
export function CompareProd({ base, model, refreshKey }: { base: string; model: string; refreshKey: number }) {
  const [res, setRes] = useState<Compared | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [key, setKey] = useState('')
  const [open, setOpen] = useState<string | null>(null)

  const run = async (k = key) => {
    if (!model) return
    setBusy(true); setError(null)
    try { setRes(await api.post<Compared>(`${base}/ide/compare`, { name: model, key: k || undefined })) }
    catch (e) { setRes(null); setError((e as Error).message) }
    finally { setBusy(false) }
  }
  useEffect(() => { setRes(null); setError(null); setKey(''); if (refreshKey > 0) run('') }, [model, refreshKey])  // eslint-disable-line react-hooks/exhaustive-deps

  if (!model) return <p className="sub">Open a model to compare it with Production.</p>
  const env = res?.environment ?? 'Production'
  const v = res?.values
  const diffCols = (res?.profile ?? []).filter((c) => c.changed.length || c.top_changed)
  return (
    <div className="compare">
      <div className="row" style={{ gap: 8, marginBottom: 8, alignItems: 'center' }}>
        <button className="primary" onClick={() => run()} disabled={busy}>{busy ? 'Comparing…' : res ? 'Compare again' : `Compare ${model} to ${env}`}</button>
        {res?.key_candidates && (
          <label className="sub">Match rows by{' '}
            <select value={key || res.key || ''} onChange={(e) => { setKey(e.target.value); run(e.target.value) }} disabled={busy}>
              {!res.key && <option value="">(no key)</option>}
              {res.key_candidates.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
        )}
        <span className="sub">Reads your table and {env}'s. Run the model first so your table is current.</span>
      </div>
      {error && <div className="error">{error}</div>}
      {res?.new_model && <p className="sub">{res.note}</p>}
      {res && !res.new_model && res.rows && (
        <>
          <div className="sub" style={{ marginBottom: 6 }}>
            <span className="mono">{res.dev_relation}</span> (yours) vs <span className="mono">{res.prod_relation}</span> ({env})
            {res.mode === 'fetch' ? ' · separate databases: rows are matched here' : ' · same database: rows are matched in the warehouse'}
          </div>
          <div className="row" style={{ gap: 12, flexWrap: 'wrap', marginBottom: 8 }}>
            <span className="badge">{n(res.rows.prod)} rows in {env}</span>
            <span className="badge">{n(res.rows.dev)} rows yours ({delta(res.rows.prod, res.rows.dev)})</span>
            {v && !v.skipped && <>
              <span className={'badge ' + (v.added ? 'b-ok' : '')}>{n(v.added)} added</span>
              <span className={'badge ' + (v.removed ? 'b-warn' : '')}>{n(v.removed)} removed</span>
              <span className={'badge ' + (v.changed ? 'b-warn' : '')}>{n(v.changed)} changed</span>
            </>}
            {(res.schema ?? []).every((s) => s.status === 'same') && <span className="badge b-ok">same columns</span>}
            {!!res.masked?.length && <span className="badge b-warn" title={res.masked.join(', ')}>{res.masked.length} sensitive column{res.masked.length === 1 ? '' : 's'} hidden</span>}
          </div>
          {(res.schema ?? []).some((s) => s.status !== 'same') && (
            <div style={{ marginBottom: 8 }}>
              <b>Columns</b>
              <ul className="plain">
                {(res.schema ?? []).filter((s) => s.status !== 'same').map((s) => (
                  <li key={s.name}>
                    <span className={'badge ' + (s.status === 'added' ? 'b-ok' : 'b-warn')}>{s.status === 'type_changed' ? 'type changed' : s.status}</span>{' '}
                    <span className="mono">{s.name}</span>{' '}
                    <span className="sub">{s.status === 'added' ? s.dev_type : s.status === 'removed' ? `was ${s.prod_type}` : `${s.prod_type} → ${s.dev_type}`}</span>
                  </li>
                ))}
              </ul>
              {(res.schema ?? []).some((s) => s.status === 'removed') && <div className="sub">Removed columns can break models and dashboards that read them. Check Lineage first.</div>}
            </div>
          )}
          {v?.skipped && <p className="sub">{v.note}</p>}
          {v && !v.skipped && (
            <div style={{ marginBottom: 8 }}>
              <b>Values</b> <span className="sub">matched by <span className="mono">{res.key}</span>{v.compared ? ` · ${n(v.compared)} keys compared` : ''}</span>
              {v.note && <div className="sub">{v.note}</div>}
              {!!v.changed_by_column && !!Object.keys(v.changed_by_column).length && (
                <div className="sub" style={{ margin: '4px 0' }}>Changed values per column: {Object.entries(v.changed_by_column).map(([c, k]) => `${c} (${n(k)})`).join(', ')}</div>
              )}
              {!!v.samples?.length && (
                <div className="table-wrap"><table className="results">
                  <thead><tr><th>{res.key}</th><th>column</th><th>{env}</th><th>yours</th></tr></thead>
                  <tbody>{v.samples.flatMap((s, i) => s.changes.map((c, j) => (
                    <tr key={`${i}-${j}`}>{j === 0 ? <td rowSpan={s.changes.length}>{show(s.key)}</td> : null}<td>{c.column}</td><td>{show(c.prod)}</td><td>{show(c.dev)}</td></tr>
                  )))}</tbody>
                </table></div>
              )}
              {!!v.added_keys?.length && <div className="sub">New keys: <span className="mono">{v.added_keys.map(show).join(', ')}</span>{(v.added ?? 0) > v.added_keys.length ? ' …' : ''}</div>}
              {!!v.removed_keys?.length && <div className="sub">Keys no longer there: <span className="mono">{v.removed_keys.map(show).join(', ')}</span>{(v.removed ?? 0) > v.removed_keys.length ? ' …' : ''}</div>}
            </div>
          )}
          <div>
            <b>Profile</b> <span className="sub">{diffCols.length ? `${diffCols.length} of ${res.profile?.length} columns differ` : 'no column differs'}{res.columns_truncated ? ' (first 60 columns)' : ''}</span>
            <div className="table-wrap"><table className="results">
              <thead><tr><th>column</th><th>nulls %</th><th>distinct</th><th>min</th><th>max</th><th>mean</th></tr></thead>
              <tbody>{(res.profile ?? []).map((c) => (
                <Fragment key={c.name}>
                  <tr onClick={() => setOpen(open === c.name ? null : c.name)} style={{ cursor: c.prod_top || c.dev_top ? 'pointer' : undefined }}>
                    <td title={c.type}>{c.name}{(c.prod_top || c.dev_top) ? (c.top_changed ? ' ▾ top values differ' : ' ▾') : ''}</td>
                    {(['null_pct', 'distinct', 'min', 'max', 'mean'] as const).map((k) => (
                      <td key={k} className={c.changed.includes(k) ? 'diff' : ''} style={c.changed.includes(k) ? { background: 'var(--warn-soft)' } : undefined}>
                        {c.changed.includes(k) ? <>{show(c.prod[k])} → <b>{show(c.dev[k])}</b></> : show(c.dev[k])}
                      </td>
                    ))}
                  </tr>
                  {open === c.name && (
                    <tr><td colSpan={6}>
                      <div className="row" style={{ gap: 24 }}>
                        {([['prod', env, c.prod_top], ['dev', 'Yours', c.dev_top]] as const).map(([k, label, top]) => (
                          <div key={k}><b>{label}</b>{(top ?? []).map(([val, cnt]) => <div key={String(val)} className="mono">{show(val)} · {n(cnt)}</div>)}</div>
                        ))}
                      </div>
                    </td></tr>
                  )}
                </Fragment>
              ))}</tbody>
            </table></div>
          </div>
        </>
      )}
    </div>
  )
}
