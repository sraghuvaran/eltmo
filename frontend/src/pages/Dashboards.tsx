import { Fragment, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, type BiConnection, type BiDashboard, type BiKind, type BiOverview } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import { safeUrl } from '../components/safeUrl'

const MASK = '••••••••'
const STATUS: Record<string, [string, string]> = {
  ok: ['b-ok', 'reads valid columns'],
  broken: ['b-bad', 'reads missing columns'],
  external: ['', 'not built by dbt'],
}
const INTERVALS: [number, string][] = [[0, 'Only when I click Sync'], [60, 'Every hour'], [360, 'Every 6 hours'], [1440, 'Every day']]

function ConnectionForm({ projectId, kinds, conn, onDone }: { projectId: string; kinds: BiKind[]; conn?: BiConnection; onDone: () => void }) {
  const [kind, setKind] = useState(conn?.kind ?? kinds[0]?.kind ?? 'metabase')
  const [name, setName] = useState(conn?.name ?? '')
  const [minutes, setMinutes] = useState(conn?.sync_minutes ?? 360)
  const [cfg, setCfg] = useState<Record<string, string>>(conn?.config ?? {})
  const [err, setErr] = useState<string | null>(null)
  const spec = kinds.find((k) => k.kind === kind)
  const save = async () => {
    setErr(null)
    try {
      const body = { name: name || spec?.label || kind, kind, config: cfg, sync_minutes: minutes }
      if (conn) await api.put(`/api/bi-connections/${conn.id}`, body)
      else await api.post(`/api/projects/${projectId}/bi-connections`, body)
      onDone()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <div className="panel" style={{ marginTop: 10 }}>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 1 }}>
          <label>BI tool</label>
          <select value={kind} disabled={!!conn} onChange={(e) => { setKind(e.target.value); setCfg({}) }}>
            {kinds.map((k) => <option key={k.kind} value={k.kind}>{k.label}</option>)}
          </select>
        </div>
        <div className="field" style={{ flex: 1 }}>
          <label>Name</label>
          <input value={name} placeholder={spec?.label} onChange={(e) => setName(e.target.value)} />
        </div>
      </div>
      <div className="row" style={{ flexWrap: 'wrap' }}>
        {spec?.fields.map((f) => (
          <div className="field" key={f.name} style={{ flex: '1 1 260px' }}>
            <label>{f.label}{f.required ? '' : ' (optional)'}</label>
            <input type={f.secret ? 'password' : 'text'} className={f.secret ? 'mono' : ''} value={cfg[f.name] ?? ''}
              placeholder={f.placeholder || (f.secret ? 'Or a vault reference such as ${vault:secret/data/bi#key}' : '')}
              autoComplete="off" onChange={(e) => setCfg({ ...cfg, [f.name]: e.target.value })} />
            {f.help && <div className="hint">{f.help}</div>}
            {f.secret && conn && cfg[f.name] === MASK && <div className="hint">Stored encrypted; leave as is to keep it.</div>}
          </div>
        ))}
      </div>
      <div className="field">
        <label>Sync</label>
        <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
          {INTERVALS.map(([m, l]) => <option key={m} value={m}>{l}</option>)}
        </select>
      </div>
      <div className="row">
        <button className="primary" onClick={save}>{conn ? 'Save' : 'Add connection'}</button>
        <button onClick={onDone}>Cancel</button>
      </div>
    </div>
  )
}

function Detail({ d, projectId }: { d: BiDashboard; projectId: string }) {
  return (
    <div style={{ padding: '4px 14px 12px' }}>
      {d.description && <p className="sub">{d.description}</p>}
      {d.issues.length > 0 && (
        <div className="error"><b>Needs attention</b><ul style={{ margin: '6px 0 0 18px', padding: 0 }}>{d.issues.map((i) => <li key={i}>{i}</li>)}</ul></div>
      )}
      <table>
        <thead><tr><th>Reads</th><th>Columns it uses</th><th>In charts</th></tr></thead>
        <tbody>
          {d.upstream.map((u) => (
            <tr key={u.unique_id}>
              <td><Link className="mono" to={`/p/${projectId}/catalog/${encodeURIComponent(u.unique_id)}`}>{u.name}</Link> <span className="sub">{u.resource_type}</span></td>
              <td>
                {u.columns.length === 0 ? <span className="sub">{d.granularity === 'dataset' ? 'The tool does not say which' : 'No named columns'}</span> : u.columns.map((c) => (
                  <Link key={c.name} className={`badge ${c.status === 'missing' ? 'b-bad' : ''}`} style={{ marginRight: 4 }}
                    to={`/p/${projectId}/lineage?focus=${encodeURIComponent(u.unique_id)}&column=${encodeURIComponent(c.name)}`}
                    title={c.status === 'missing' ? 'Not a column of this model any more' : 'Show column lineage'}>{c.name}</Link>
                ))}
              </td>
              <td className="sub">{u.charts.join(', ')}</td>
            </tr>
          ))}
          {d.external.map((x) => (
            <tr key={x.relation}><td className="mono sub">{x.relation}</td><td className="sub">not a dbt model, source or seed</td><td className="sub">{x.charts.join(', ')}</td></tr>
          ))}
        </tbody>
      </table>
      {d.granularity === 'dataset' && <p className="hint">This tool reports the tables of a dataset, not the columns each report uses, so lineage is to the table and columns are those the dataset holds.</p>}
    </div>
  )
}

export default function Dashboards() {
  const { projectId } = useParams()
  const { can, canProject } = useSession()
  const base = `/api/projects/${projectId}`
  const [tick, setTick] = useState(0)
  const { data, error } = useApi<BiOverview>(`${base}/bi`, [tick])
  const [adding, setAdding] = useState(false)
  const [editing, setEditing] = useState<number | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [open, setOpen] = useState<number | null>(null)
  const [q, setQ] = useState('')
  const [only, setOnly] = useState('')
  const done = () => { setAdding(false); setEditing(null); setTick((t) => t + 1) }
  const act = async (key: string, fn: () => Promise<string>) => {
    setBusy(key); setErr(null); setMsg(null)
    try { setMsg(await fn()) } catch (e) { setErr((e as Error).message) } finally { setBusy(null); setTick((t) => t + 1) }
  }
  const sync = (c: BiConnection) => act(`s${c.id}`, async () => {
    const r = await api.post<{ dashboards: number; charts: number; broken: number }>(`/api/bi-connections/${c.id}/sync`, {})
    return `Synced ${r.dashboards} dashboards (${r.charts} charts)${r.broken ? `; ${r.broken} read columns that no longer exist` : ''}.`
  })
  const test = (c: BiConnection) => act(`t${c.id}`, async () => {
    const r = await api.post<{ dashboards: number; charts: number }>(`/api/bi-connections/${c.id}/test`, {})
    return `Connected: ${r.dashboards} dashboards, ${r.charts} charts. Nothing was saved.`
  })
  const exposures = (c: BiConnection) => act(`e${c.id}`, async () => {
    const r = await api.post<{ path: string; exposures: number; skipped: number }>(`/api/bi-connections/${c.id}/exposures`, {})
    return `Wrote ${r.exposures} dbt exposures to ${r.path}${r.skipped ? ` (${r.skipped} dashboards read no dbt model and were left out)` : ''}. Commit it from Git to make them part of the project.`
  })
  const remove = async (c: BiConnection) => {
    if (!confirm(`Remove ${c.name} and its synced dashboards? Nothing changes in the BI tool.`)) return
    await act(`d${c.id}`, async () => { await api.del(`/api/bi-connections/${c.id}`); return `Removed ${c.name}.` })
  }
  const rows = (data?.dashboards ?? []).filter((d) =>
    (!only || d.status === only) && (!q || `${d.name} ${d.owner ?? ''} ${d.folder ?? ''} ${d.upstream.map((u) => u.name).join(' ')}`.toLowerCase().includes(q.toLowerCase())))
  const conns = new Map((data?.connections ?? []).map((c) => [c.id, c]))

  return (
    <>
      <div className="spread">
        <div><h1>Dashboards</h1><p className="sub">Dashboards from your BI tools, in lineage after the models they read. A change that would break one is flagged in pull requests, data contracts and alerts.</p></div>
        {canProject('admin') && !adding && <button className="primary" onClick={() => setAdding(true)}>Connect a BI tool</button>}
      </div>
      <ErrorBox error={error ?? err} />
      {!data && !error && <Loading />}
      {msg && <div className="notice">{msg}</div>}
      {adding && data && <ConnectionForm projectId={projectId!} kinds={data.kinds} onDone={done} />}

      {data && data.connections.length > 0 && (
        <div className="panel" style={{ padding: 0 }}>
          <table>
            <thead><tr><th>Connection</th><th>Tool</th><th>Dashboards</th><th>Last sync</th><th></th></tr></thead>
            <tbody>
              {data.connections.map((c) => (
                <Fragment key={c.id}>
                  <tr>
                    <td><b>{c.name}</b></td>
                    <td>{data.kinds.find((k) => k.kind === c.kind)?.label ?? c.kind}</td>
                    <td>{c.dashboards}</td>
                    <td>
                      {c.last_sync_at ? fmtTime(c.last_sync_at) : 'never'} {c.last_status === 'failed' && <span className="badge b-bad" title={c.last_error ?? ''}>failed</span>}
                      {c.last_error && <div className="hint">{c.last_error}</div>}
                      <div className="hint">{INTERVALS.find(([m]) => m === c.sync_minutes)?.[1] ?? `Every ${c.sync_minutes} min`}</div>
                    </td>
                    <td>
                      <div className="row" style={{ justifyContent: 'flex-end', gap: 4 }}>
                        {can('developer') && <button disabled={!!busy} onClick={() => sync(c)}>{busy === `s${c.id}` ? 'Syncing…' : 'Sync now'}</button>}
                        {can('developer') && c.dashboards > 0 && <button disabled={!!busy} onClick={() => exposures(c)} title="Write the dashboards as dbt exposures in your workspace">Write dbt exposures</button>}
                        {canProject('admin') && <button disabled={!!busy} onClick={() => test(c)}>Test</button>}
                        {canProject('admin') && <button className="ghost" onClick={() => setEditing(editing === c.id ? null : c.id)}>Edit</button>}
                        {canProject('admin') && <button className="ghost" onClick={() => remove(c)}>Remove</button>}
                      </div>
                    </td>
                  </tr>
                  {editing === c.id && <tr><td colSpan={5}><ConnectionForm projectId={projectId!} kinds={data.kinds} conn={c} onDone={done} /></td></tr>}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {data && data.connections.length === 0 && !adding && (
        <Empty>
          <p><b>No BI tool connected yet.</b></p>
          <p className="sub">Connect Metabase, Apache Superset or Power BI with a read-only account. Eltmo reads dashboards and the tables they query, never the data, and stores the credentials encrypted.</p>
          {canProject('admin') && <button className="primary" onClick={() => setAdding(true)}>Connect a BI tool</button>}
        </Empty>
      )}

      {data && data.dashboards.length > 0 && (
        <>
          <div className="impact-stats">
            <div><b>{data.counts.dashboards}</b><span>dashboards</span></div>
            <div><b>{data.counts.broken}</b><span>read missing columns</span></div>
            <div><b>{data.counts.external}</b><span>not built by dbt</span></div>
          </div>
          <div className="row">
            <input placeholder="Search dashboards, owners or models" value={q} onChange={(e) => setQ(e.target.value)} style={{ flex: 1 }} />
            <select value={only} onChange={(e) => setOnly(e.target.value)}>
              <option value="">All</option><option value="broken">Reading missing columns</option><option value="ok">Healthy</option><option value="external">Not built by dbt</option>
            </select>
            <Link to={`/p/${projectId}/lineage`}><button>Open lineage</button></Link>
          </div>
          <div className="panel" style={{ padding: 0 }}>
            <table>
              <thead><tr><th>Dashboard</th><th>Tool</th><th>Owner</th><th>Reads</th><th>Status</th></tr></thead>
              <tbody>
                {rows.map((d) => (
                  <Fragment key={d.id}>
                    <tr onClick={() => setOpen(open === d.id ? null : d.id)} style={{ cursor: 'pointer' }}>
                      <td>
                        <b>{d.name}</b> <span className="sub">{d.kind}{d.folder ? ` · ${d.folder}` : ''}</span>
                        {d.url && <> <a href={safeUrl(d.url)} target="_blank" rel="noreferrer" onClick={(e) => e.stopPropagation()}>open ↗</a></>}
                      </td>
                      <td>{conns.get(d.connection_id)?.name}</td>
                      <td>{d.owner ?? <span className="sub">unknown</span>}</td>
                      <td className="mono" style={{ fontSize: 12 }}>{d.upstream.slice(0, 4).map((u) => u.name).join(', ')}{d.upstream.length > 4 ? ` +${d.upstream.length - 4}` : ''}</td>
                      <td><span className={`badge ${STATUS[d.status][0]}`} title={STATUS[d.status][1]}>{d.status === 'ok' ? 'healthy' : d.status === 'broken' ? 'broken' : 'external'}</span></td>
                    </tr>
                    {open === d.id && <tr><td colSpan={5} style={{ padding: 0 }}><Detail d={d} projectId={projectId!} /></td></tr>}
                  </Fragment>
                ))}
                {rows.length === 0 && <tr><td colSpan={5} className="sub">No dashboards match.</td></tr>}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  )
}
