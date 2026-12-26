import { useState } from 'react'
import { useApi, fmtTime } from './common'
import type { Environment } from '../api'

type TableHealth = { table: string; rows_total: number; last_rows: number; loads: number; last_loaded_at: string | null; age_minutes: number | null; stale: boolean }
type SchemaChange = { kind: string; table: string; detail: string; run_id: number; at: string }
type SyncRun = { id: number; status: string; started_at: string; finished_at: string | null; elapsed: number | null; rows_total: number | null; schema_changes: SchemaChange[] }
type PipelineHealth = {
  name: string; status: 'healthy' | 'stale' | 'failing' | 'never' | 'running'; stale_after_minutes: number
  last_success_at: string | null; age_minutes: number | null; last_rows: number | null
  tables: TableHealth[]; schema_changes: SchemaChange[]; runs: SyncRun[]
}
type Health = { pipelines: PipelineHealth[]; counts: Record<string, number> }

const BADGE: Record<string, [string, string]> = {
  healthy: ['b-ok', 'Healthy'], stale: ['b-warn', 'Stale'], failing: ['b-bad', 'Last load failed'],
  never: ['', 'Never loaded'], running: ['', 'Loading…'],
}

export function ago(minutes: number | null | undefined) {
  if (minutes === null || minutes === undefined) return '–'
  if (minutes < 1) return 'just now'
  if (minutes < 90) return `${Math.round(minutes)} min ago`
  if (minutes < 48 * 60) return `${(minutes / 60).toFixed(1).replace(/\.0$/, '')} h ago`
  return `${Math.round(minutes / 1440)} days ago`
}

const n = (v: number | null | undefined) => (v === null || v === undefined ? '–' : v.toLocaleString())

function Row({ p }: { p: PipelineHealth }) {
  const [open, setOpen] = useState(false)
  const [cls, label] = BADGE[p.status] ?? ['', p.status]
  const max = Math.max(1, ...p.runs.map((r) => r.rows_total ?? 0))
  return (
    <>
      <tr data-testid={`sync-${p.name}`} onClick={() => setOpen(!open)} style={{ cursor: 'pointer' }}>
        <td style={{ whiteSpace: 'nowrap' }}><b className="mono">{p.name}</b></td>
        <td><span className={`badge ${cls}`}>{label}</span>{p.schema_changes.length > 0 && <span className="badge b-warn" style={{ marginLeft: 6 }} title="Schema changed in the loads kept">schema changed</span>}</td>
        <td title={fmtTime(p.last_success_at)}>{ago(p.age_minutes)}</td>
        <td>{n(p.last_rows)}</td>
        <td>{p.tables.length}</td>
        <td className="hint">every {ago(p.stale_after_minutes).replace(' ago', '')}</td>
        <td>{open ? '▾' : '▸'}</td>
      </tr>
      {open && (
        <tr>
          <td colSpan={7} style={{ background: 'var(--bg)' }}>
            <div className="row" style={{ alignItems: 'flex-start', gap: 24, flexWrap: 'wrap' }}>
              <div style={{ flex: 2, minWidth: 280 }}>
                <h3>Tables</h3>
                {p.tables.length === 0 ? <div className="hint">No load has reported tables yet.</div> : (
                  <table>
                    <thead><tr><th>Table</th><th>Last loaded</th><th>Rows last load</th><th>Rows, last {p.runs.length} runs</th></tr></thead>
                    <tbody>
                      {p.tables.map((t) => (
                        <tr key={t.table}>
                          <td className="mono" style={{ whiteSpace: 'nowrap' }}>{t.table}</td>
                          <td>{t.stale ? <span className="badge b-warn">stale</span> : null} {ago(t.age_minutes)}</td>
                          <td>{n(t.last_rows)}</td><td>{n(t.rows_total)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
              <div style={{ flex: 1, minWidth: 260 }}>
                <h3>Schema changes</h3>
                {p.schema_changes.length === 0 ? <div className="hint">None detected.</div> : (
                  <ul style={{ margin: 0, paddingLeft: 18 }}>
                    {p.schema_changes.slice(0, 12).map((c, i) => (
                      <li key={i}><span className="mono">{c.table}</span>: {c.detail} <span className="hint">({fmtTime(c.at)}, run #{c.run_id})</span></li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
            <h3 style={{ marginTop: 12 }}>Rows per run</h3>
            {p.runs.length === 0 ? <div className="hint">No runs yet.</div> : (
              <div style={{ display: 'flex', alignItems: 'flex-end', gap: 3, height: 56 }} aria-label="Rows loaded per run">
                {[...p.runs].reverse().map((r) => (
                  <div key={r.id} title={`Run #${r.id}, ${fmtTime(r.started_at)}: ${r.status}${r.rows_total === null ? '' : `, ${r.rows_total} rows`}`}
                    style={{ width: 12, height: r.status === 'success' ? Math.max(3, ((r.rows_total ?? 0) / max) * 52) : 52, borderRadius: 2,
                      background: r.status === 'success' ? 'var(--accent)' : r.status === 'running' ? 'var(--load)' : 'var(--attention)', opacity: r.status === 'success' ? 1 : 0.55 }} />
                ))}
              </div>
            )}
          </td>
        </tr>
      )}
    </>
  )
}

/** Freshness, rows loaded and schema changes for every dlt pipeline. */
export default function SyncHealth({ base, reloadKey }: { base: string; reloadKey?: unknown }) {
  const { data: envs } = useApi<Environment[]>(`${base}/environments`)
  const deployed = (envs ?? []).filter((e) => e.kind !== 'development')
  const [env, setEnv] = useState<number | null>(null)
  const { data } = useApi<Health>(`${base}/ingest/health${env ? `?environment_id=${env}` : ''}`, [reloadKey, env])
  if (!data || (data.pipelines.length === 0 && env === null)) return null
  const c = data.counts
  return (
    <div className="panel" style={{ marginBottom: 16 }} data-testid="sync-health">
      <div className="spread" style={{ flexWrap: 'wrap', gap: 8 }}>
        <h2 style={{ margin: 0 }}>Sync health</h2>
        {deployed.length > 0 && (
          <div className="seg">
            <button className={env === null ? 'on' : ''} onClick={() => setEnv(null)}>Development</button>
            {deployed.map((e) => <button key={e.id} className={env === e.id ? 'on' : ''} onClick={() => setEnv(e.id)}>{e.name}</button>)}
          </div>
        )}
      </div>
      <p className="hint" style={{ margin: '6px 0 8px' }}>
        {env === null ? 'Loads you ran in your workspace, and Development jobs.' : `Loads that jobs ran in ${deployed.find((e) => e.id === env)?.name}, into its own database.`}
      </p>
      {data.pipelines.length === 0 && <p className="hint">No pipelines on this environment's branch yet.</p>}
      <div className="chip-row" style={{ marginBottom: 8 }}>
        <span className="badge b-ok">{c.healthy} healthy</span>
        {c.stale > 0 && <span className="badge b-warn">{c.stale} stale</span>}
        {c.failing > 0 && <span className="badge b-bad">{c.failing} failing</span>}
        {c.never > 0 && <span className="badge">{c.never} never loaded</span>}
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Pipeline</th><th>Status</th><th>Last successful load</th><th>Rows last load</th><th>Tables</th><th>Stale after</th><th /></tr></thead>
        <tbody>{data.pipelines.map((p) => <Row key={p.name} p={p} />)}</tbody>
      </table></div>
      <p className="hint" style={{ marginBottom: 0 }}>
        Set a pipeline's limit with <code>freshness_minutes</code> in <code>ingest/pipelines.yml</code> (default 24 h). Alerts for stale syncs, failed loads and schema changes go to the channels subscribed on the Alerts page.
      </p>
    </div>
  )
}
