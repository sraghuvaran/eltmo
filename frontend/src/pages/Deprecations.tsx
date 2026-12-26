import { useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api, qs } from '../api'
import { useSession } from '../components/auth'
import Combobox from '../components/Combobox'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import { EditNotice, useFileEditing } from '../components/editing'

interface Impact { downstream: number; dashboards: number; consumers: number; readers: number }
interface Person { who: string; kind: string; why: string; told?: boolean; reason?: string }
interface Dep {
  id: number; uid: string; name: string; status: string; remove_after: string | null; replaced_by: string | null; reason: string | null
  announced_by: string | null; announced_at: string; closed_at: string | null; present: boolean
  notified: Person[]; acks: { user: string; at: string }[]
  days_left?: number | null; state?: 'announced' | 'due'; impact?: Impact; ready_to_remove?: boolean; blockers?: string[]
  downstream?: { unique_id: string; name: string; type: string; direct: boolean; owner: string | null }[]
  dashboards?: { name: string; url?: string }[]; consumers?: { contract: string; consumer: string; contact?: string }[]; still_reading?: string[]
}
interface Overview {
  environment: string; notice_days: number; deprecations: Dep[]
  unannounced: { unique_id: string; name: string; deprecation_date: string | null; readers: number }[]
  counts: { announced: number; ready: number; due: number }
}

const plusDays = (n: number) => new Date(Date.now() + n * 86400000).toISOString().slice(0, 10)

function StartForm({ projectId, uid, notice, onDone, onCancel }: { projectId: string; uid: string; notice: number; onDone: () => void; onCancel: () => void }) {
  const base = `/api/projects/${projectId}`
  const { data: catalog } = useApi<{ nodes: { unique_id: string; name: string; resource_type: string; from_package?: boolean }[] }>(`${base}/catalog`)
  const { canProject } = useSession()
  const [model, setModel] = useState(uid)
  const [date, setDate] = useState(plusDays(Math.max(notice, 14) + 16))
  const [by, setBy] = useState('')
  const [reason, setReason] = useState('')
  const [force, setForce] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const { data: impact } = useApi<{ downstream: { name: string }[]; dashboards: { name: string }[]; consumers: { consumer: string }[]; readers: { user: string; queries: number }[]; queries_30d: number }>(
    model ? `${base}/deprecations/impact${qs({ uid: model })}` : null, [model])
  const nodes = (catalog?.nodes ?? []).filter((n) => ['model', 'seed', 'snapshot'].includes(n.resource_type) && !n.from_package)
  const go = async () => {
    setErr(null)
    try { await api.post(`${base}/deprecations`, { uid: model, remove_after: date, replaced_by: by || null, reason: reason || null, force }); onDone() } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h2>Deprecate a model</h2>
      <p className="hint">This writes <span className="mono">deprecation_date</span> into the model's YAML in your workspace and emails everyone affected. Afterwards you see who was reached. The model stays until you remove it in a pull request, after the date.</p>
      <ErrorBox error={err} />
      <div className="grid g2">
        <label>Model<Combobox ariaLabel="Model" value={model} onChange={setModel} placeholder="Search models…" options={nodes.map((n) => ({ value: n.unique_id, label: n.name, hint: n.resource_type }))} /></label>
        <label>Remove on or after<input type="date" value={date} onChange={(e) => setDate(e.target.value)} /></label>
        <label>Replaced by (optional)<input value={by} onChange={(e) => setBy(e.target.value)} placeholder="orders_v2" /></label>
        <label>Reason (optional)<input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Merged into the new orders model" /></label>
      </div>
      {impact && (
        <div className="notice" style={{ marginTop: 10 }}>
          <b>Who is affected:</b> {impact.downstream.length} downstream {impact.downstream.length === 1 ? 'node' : 'nodes'}
          {impact.downstream.length > 0 && <> ({impact.downstream.slice(0, 5).map((d) => d.name).join(', ')}{impact.downstream.length > 5 ? '…' : ''})</>}, {impact.dashboards.length} dashboards and reports, {impact.consumers.length} contract consumers,
          {' '}queried {impact.queries_30d} times in 30 days{impact.readers.length > 0 && <> by {impact.readers.slice(0, 5).map((r) => r.user).join(', ')}</>}.
        </div>
      )}
      {canProject('admin') && <label className="row" style={{ gap: 8, marginTop: 8 }}><input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />Skip the {notice}-day notice period (admins)</label>}
      <div className="row" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
        <button onClick={onCancel}>Cancel</button>
        <button className="primary" disabled={!model || !date} onClick={go}>Announce deprecation</button>
      </div>
    </div>
  )
}

/** Who got the email, and who still has to be told another way, with why. */
function Told({ people, again }: { people: Person[]; again?: () => Promise<void> }) {
  const [busy, setBusy] = useState(false)
  const yes = people.filter((p) => p.told)
  const no = people.filter((p) => !p.told)
  if (!people.length) return <div className="hint" style={{ marginTop: 6 }}>Nobody to tell: no owner, reader or consumer was found.</div>
  return (
    <div style={{ marginTop: 6 }}>
      {yes.length > 0 && <div className="hint">Emailed: {yes.slice(0, 12).map((p) => p.who).join(', ')}{yes.length > 12 ? '…' : ''}</div>}
      {no.length > 0 && (
        <details>
          <summary>{no.length} not told yet: {no.slice(0, 4).map((p) => p.who).join(', ')}{no.length > 4 ? '…' : ''}</summary>
          <ul style={{ margin: '4px 0', paddingLeft: 18 }}>
            {no.map((p) => <li key={p.who}>{p.who} <span className="sub">{p.why}{p.reason ? ` · ${p.reason}` : ''}</span></li>)}
          </ul>
          {again && <button disabled={busy} onClick={async () => { setBusy(true); await again(); setBusy(false) }}>{busy ? 'Emailing…' : 'Try to email them again'}</button>}
        </details>
      )}
    </div>
  )
}

function DepCard({ d, projectId, reload, canEdit, me }: { d: Dep; projectId: string; reload: () => void; canEdit: boolean; me: string | null }) {
  const [err, setErr] = useState<string | null>(null)
  const base = `/api/projects/${projectId}`
  const act = async (what: 'cancel' | 'acknowledge' | 'tell') => {
    if (what === 'cancel' && !window.confirm(`Cancel the deprecation of ${d.name}? The deprecation date and the deprecated label are removed from its YAML in your workspace.`)) return
    setErr(null)
    try { await api.post(`${base}/deprecations/${d.id}/${what}`, {}); reload() } catch (e) { setErr((e as Error).message) }
  }
  const open = d.status === 'announced'
  const badge = d.status !== 'announced' ? ['', d.status] : d.ready_to_remove ? ['b-ok', 'ready to remove'] : d.state === 'due' ? ['b-bad', 'past its date'] : ['b-warn', `${d.days_left} days left`]
  return (
    <div className="panel" style={{ marginBottom: 12 }}>
      <div className="row" style={{ justifyContent: 'space-between' }}>
        <div>
          <Link to={`/p/${projectId}/catalog/${encodeURIComponent(d.uid)}`}><b>{d.name}</b></Link> <span className={`badge ${badge[0]}`}>{badge[1]}</span>
          <div className="hint">Remove on or after {d.remove_after}{d.replaced_by ? ` · use ${d.replaced_by} instead` : ''} · announced {fmtTime(d.announced_at)}{d.announced_by ? ` by ${d.announced_by}` : ''}</div>
          {d.reason && <div>{d.reason}</div>}
        </div>
        {open && (
          <div className="row">
            {me && <button onClick={() => act('acknowledge')} disabled={d.acks.some((a) => a.user === me)}>{d.acks.some((a) => a.user === me) ? 'You acknowledged' : 'I have seen this'}</button>}
            {canEdit && <button className="ghost danger" onClick={() => act('cancel')}>Cancel</button>}
          </div>
        )}
      </div>
      <ErrorBox error={err} />
      {open && d.impact && (
        <>
          <div className="row" style={{ marginTop: 8, gap: 16 }}>
            <span>{d.impact.downstream} downstream</span><span>{d.impact.dashboards} dashboards and reports</span><span>{d.impact.consumers} contract consumers</span>
            <span>{d.acks.length} of {d.notified.length} acknowledged</span>
          </div>
          {d.blockers && d.blockers.length > 0 && <div className="error" style={{ marginTop: 8 }}>Not safe to remove yet: {d.blockers.join('; ')}</div>}
          {d.downstream && d.downstream.length > 0 && <div className="hint" style={{ marginTop: 6 }}>Downstream: {d.downstream.slice(0, 10).map((x) => x.name + (x.owner ? ` (${x.owner})` : '')).join(', ')}{d.downstream.length > 10 ? '…' : ''}</div>}
          <Told people={d.notified} again={canEdit ? () => act('tell') : undefined} />
          {d.acks.length > 0 && <div className="hint">Acknowledged by {d.acks.map((a) => a.user).join(', ')}</div>}
        </>
      )}
    </div>
  )
}

export default function Deprecations() {
  const { projectId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const { can, canProject, user } = useSession()
  const { canEdit, reason } = useFileEditing()
  const { data, error, reload, loading } = useApi<Overview>(`/api/projects/${projectId}/deprecations`)
  const [starting, setStarting] = useState<string | null>(params.get('uid'))
  const [err, setErr] = useState<string | null>(null)
  const [tab, setTab] = useState<'open' | 'closed'>('open')
  useEffect(() => { if (params.get('uid')) setParams({}, { replace: true }) }, [])  // eslint-disable-line
  const open = (data?.deprecations ?? []).filter((d) => d.status === 'announced')
  const closed = (data?.deprecations ?? []).filter((d) => d.status !== 'announced')
  const setNotice = async (n: number) => { try { await api.put(`/api/projects/${projectId}/deprecations/settings`, { notice_days: n }); reload() } catch (e) { setErr((e as Error).message) } }
  const me = user.id ? user.username : null
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Deprecations</h1>
          <p className="sub">Retire models without surprising anyone: announce a date, tell everyone who reads the model, and remove it once nothing does.</p>
        </div>
        {can('developer') && canEdit && <button className="primary" onClick={() => setStarting('')}>Deprecate a model</button>}
      </div>
      <EditNotice reason={can('developer') ? reason : null} />
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {starting !== null && <StartForm projectId={projectId} uid={starting} notice={data?.notice_days ?? 14} onCancel={() => setStarting(null)} onDone={() => { setStarting(null); reload() }} />}
      {data && (
        <div className="grid g3" style={{ marginBottom: 16 }}>
          <div className="panel stat"><div className="v">{data.counts.announced}</div><div className="l">Announced</div></div>
          <div className="panel stat"><div className="v">{data.counts.due}</div><div className="l">Past their date</div></div>
          <div className="panel stat"><div className="v">{data.counts.ready}</div><div className="l">Ready to remove</div></div>
        </div>
      )}
      {data && data.unannounced.length > 0 && (
        <div className="notice" style={{ marginBottom: 12 }}>
          <b>Deprecated in YAML, but nobody was told:</b>
          {data.unannounced.map((u) => (
            <div key={u.unique_id}>{u.name}{u.deprecation_date ? ` (date ${u.deprecation_date})` : ''}, read by {u.readers} {can('developer') && canEdit && <button className="ghost" onClick={() => setStarting(u.unique_id)}>Announce</button>}</div>
          ))}
        </div>
      )}
      <div className="tabs">
        <button className={tab === 'open' ? 'on' : ''} onClick={() => setTab('open')}>Announced ({open.length})</button>
        <button className={tab === 'closed' ? 'on' : ''} onClick={() => setTab('closed')}>Closed ({closed.length})</button>
      </div>
      {data && (tab === 'open' ? open : closed).map((d) => <DepCard key={d.id} d={d} projectId={projectId} reload={reload} canEdit={canEdit && can('developer')} me={me} />)}
      {data && !loading && (tab === 'open' ? open : closed).length === 0 && <Empty>{tab === 'open' ? `No announced deprecations.${can('developer') ? ' Models that nobody queries are listed on the Usage page.' : ''}` : 'Nothing closed yet.'}</Empty>}
      {data && canProject('admin') && (
        <p className="hint" style={{ marginTop: 16 }}>Minimum notice: <input type="number" min={0} style={{ width: 70 }} defaultValue={data.notice_days} onBlur={(e) => setNotice(Number(e.target.value))} /> days. Channels can subscribe to "A model is deprecated" under <Link to={`/p/${projectId}/alerts`}>Alerts and SLAs</Link>.</p>
      )}
    </>
  )
}
