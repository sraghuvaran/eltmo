import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../components/auth'
import { CertBadge, Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import { ActionBar } from '../components/ui'

interface UsageNode {
  unique_id: string; name: string; type: string; schema: string | null; owner: string | null; team: string | null; domain: string | null
  certification: string | null; queries: number; users: string[]; last_queried: string | null; sources: Record<string, number>
  downstream: number; state: 'active' | 'retirable' | 'blocked'; blockers: string[]
}
interface Settings { enabled: boolean; unused_days: number; every_minutes: number; backfill_days: number; exclude_users: string[]; keep_days: number }
interface Report {
  environment: string; days: number; settings: Settings; tracking_since: string | null; enough_history: boolean
  warehouse_log: { supported: boolean; last_sync: string | null; error: string | null; queries_read: number | null }
  counts: { tracked: number; queried: number; unused: number; retirable: number }
  nodes: UsageNode[]; top_users: { user: string; queries: number }[]
}
const STATE: Record<string, [string, string]> = { active: ['b-ok', 'in use'], retirable: ['b-bad', 'safe to retire'], blocked: ['b-warn', 'unused, but check before retiring'] }

function SettingsPanel({ projectId, data, reload }: { projectId: string; data: Report; reload: () => void }) {
  const { canProject } = useSession()
  const [err, setErr] = useState<string | null>(null)
  const s = data.settings
  const admin = canProject('admin')
  const put = async (patch: Partial<Settings>) => { try { await api.put(`/api/projects/${projectId}/usage/settings`, patch); reload() } catch (e) { setErr((e as Error).message) } }
  return (
    <div className="panel">
      <h2>Settings</h2>
      <ErrorBox error={err} />
      <div className="stack">
        <label className="row" style={{ gap: 8 }}><input type="checkbox" disabled={!admin} checked={s.enabled} onChange={(e) => put({ enabled: e.target.checked })} />Read the warehouse query log on a schedule</label>
        <div className="row">
          <div className="field"><label>Unused after (days)</label><input type="number" min={1} disabled={!admin} defaultValue={s.unused_days} onBlur={(e) => put({ unused_days: Number(e.target.value) })} /></div>
          <div className="field"><label>Read the log every (minutes)</label><input type="number" min={5} disabled={!admin} defaultValue={s.every_minutes} onBlur={(e) => put({ every_minutes: Number(e.target.value) })} /></div>
          <div className="field"><label>First read goes back (days)</label><input type="number" min={1} disabled={!admin} defaultValue={s.backfill_days} onBlur={(e) => put({ backfill_days: Number(e.target.value) })} /></div>
        </div>
        <div className="field"><label>Warehouse users that build rather than read (comma separated)</label>
          <input disabled={!admin} defaultValue={s.exclude_users.join(', ')} placeholder="airflow, fivetran" onBlur={(e) => put({ exclude_users: e.target.value.split(',').map((x) => x.trim()).filter(Boolean) })} />
        </div>
        <p className="hint">The user Eltmo and dbt connect as is always left out, and so are queries tagged by dbt. Only counts are kept, never the query text. Queries run on the SQL page and Catalog preview are counted in every warehouse.</p>
      </div>
    </div>
  )
}

export default function Usage() {
  const { projectId = '' } = useParams()
  const { can } = useSession()
  const { data, error, reload, loading } = useApi<Report>(`/api/projects/${projectId}/usage`)
  const [tab, setTab] = useState<'all' | 'unused' | 'retirable' | 'settings'>('all')
  const [filter, setFilter] = useState('')
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const sync = async () => {
    setBusy(true); setErr(null); setNote(null)
    try {
      const r = await api.post<{ supported: boolean; error: string | null; queries_read?: number }>(`/api/projects/${projectId}/usage/sync`, {})
      if (!r.supported) setNote('This warehouse keeps no per-query log Eltmo can read. Queries made on the SQL page are still counted.')
      else if (r.error) setErr(r.error)
      else setNote(`Read ${r.queries_read ?? 0} new queries from the warehouse log.`)
      reload()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const c = data?.counts
  const rows = (data?.nodes ?? []).filter((n) => (tab === 'all' || (tab === 'unused' && !n.queries) || (tab === 'retirable' && n.state === 'retirable'))
    && (!filter || [n.name, n.owner, n.team, n.domain].some((x) => (x ?? '').toLowerCase().includes(filter.toLowerCase()))))
  const link = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Usage</h1>
          <p className="sub">Who queries which tables{data ? ` in ${data.environment}` : ''}, so unused models can be found and retired without surprises.</p>
        </div>
        <ActionBar>{can('developer') && <button onClick={sync} disabled={busy}>{busy ? 'Reading…' : 'Read warehouse log now'}</button>}</ActionBar>
      </div>
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {note && <div className="notice" style={{ marginBottom: 12 }}>{note}</div>}
      {data && (
        <div className="notice" style={{ marginBottom: 12 }}>
          {data.warehouse_log.supported
            ? <>Counting queries from the warehouse log{data.warehouse_log.last_sync ? ` (last read ${fmtTime(data.warehouse_log.last_sync)})` : ' (not read yet)'} and from the SQL page.{data.warehouse_log.error && <span style={{ color: 'var(--bad)' }}> Last read failed: {data.warehouse_log.error}</span>}</>
            : <>This warehouse has no query log Eltmo can read, so only queries made on the SQL page and Catalog preview are counted. BI tools reading the tables are not visible here.</>}
          {' '}{data.tracking_since ? `Counting since ${data.tracking_since}.` : 'Nothing counted yet.'}
          {!data.enough_history && <b> Less than {data.days} days of history: treat "unused" as provisional.</b>}
        </div>
      )}
      {c && (
        <div className="grid g4" style={{ marginBottom: 16 }}>
          <div className="panel stat"><div className="v">{c.tracked}</div><div className="l">Tables and models tracked</div></div>
          <div className="panel stat"><div className="v">{c.queried}</div><div className="l">Queried in {data!.days} days</div></div>
          <div className="panel stat"><div className="v">{c.unused}</div><div className="l">Not queried</div></div>
          <div className="panel stat"><div className="v" style={c.retirable ? { color: 'var(--bad)' } : undefined}>{c.retirable}</div><div className="l">Safe to retire</div></div>
        </div>
      )}
      <div className="tabs">
        <button className={tab === 'all' ? 'on' : ''} onClick={() => setTab('all')}>All</button>
        <button className={tab === 'unused' ? 'on' : ''} onClick={() => setTab('unused')}>Not queried{c ? ` (${c.unused})` : ''}</button>
        <button className={tab === 'retirable' ? 'on' : ''} onClick={() => setTab('retirable')}>Safe to retire{c ? ` (${c.retirable})` : ''}</button>
        <button className={tab === 'settings' ? 'on' : ''} onClick={() => setTab('settings')}>Settings</button>
      </div>
      {tab === 'settings' && data && <SettingsPanel projectId={projectId} data={data} reload={reload} />}
      {tab !== 'settings' && data && (
        <>
          <div className="field" style={{ maxWidth: 320 }}><input placeholder="Filter by name, owner, team or domain" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>
          {rows.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Model</th><th>Status</th><th>Queries ({data.days} days)</th><th>People</th><th>Last queried</th><th>Owner</th><th /></tr></thead>
              <tbody>{rows.map((n) => (
                <tr key={n.unique_id}>
                  <td><Link to={link(n.unique_id)}><b>{n.name}</b></Link> <span className="sub">{n.type}</span>
                    {n.certification && n.certification !== 'draft' && <> <CertBadge value={n.certification} /></>}
                    <div className="hint">{n.downstream} downstream</div></td>
                  <td><span className={`badge ${STATE[n.state][0]}`}>{STATE[n.state][1]}</span>{n.blockers.map((b) => <div key={b} className="hint">{b}</div>)}</td>
                  <td>{n.queries}{Object.keys(n.sources).length > 1 && <div className="hint">{Object.entries(n.sources).map(([k, v]) => `${k} ${v}`).join(' · ')}</div>}</td>
                  <td>{n.users.length ? <span title={n.users.join(', ')}>{n.users.slice(0, 2).join(', ')}{n.users.length > 2 ? ` +${n.users.length - 2}` : ''}</span> : <span className="sub">nobody</span>}</td>
                  <td>{n.last_queried ? fmtTime(n.last_queried) : <span className="sub">never seen</span>}</td>
                  <td>{n.owner ?? <span className="sub">no owner</span>}{n.team && <div className="hint">{n.team}</div>}</td>
                  <td style={{ textAlign: 'right' }}>{can('developer') && n.type !== 'source' && n.state !== 'active' && <Link to={`/p/${projectId}/deprecations?uid=${encodeURIComponent(n.unique_id)}`}><button>Deprecate…</button></Link>}</td>
                </tr>
              ))}</tbody>
            </table></div>
          ) : !loading && <Empty>{data.nodes.length ? 'Nothing matches.' : 'Build the project so its models can be tracked.'}</Empty>}
          {data.top_users.length > 0 && <p className="hint">Most active: {data.top_users.map((u) => `${u.user} (${u.queries})`).join(', ')}</p>}
        </>
      )}
    </>
  )
}
