import { useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../components/auth'
import { BulkBar, useBulk, type BulkFields } from '../components/BulkEdit'
import { Empty, ErrorBox, Pending, SensitivityBadge, fmtDay as day, useApi } from '../components/common'
import { DomainLink } from '../components/Terms'
import { Spark } from '../components/profile'

interface Item {
  id: string; kind: string; name: string; text: string; to: { type: string; id: string }
  owner: string | null; steward: string | null; team: string | null; domain: string | null
  level: 'warn' | 'bad'; due: string | null; mine: boolean; nobodys: boolean
  columns?: Record<string, string>; review?: { what: string; key: string }
}
interface Settings { review_days: number; access_review_days: number; remind_weekly: boolean; email_people: boolean }
interface TodoList {
  built: boolean; environment: string; mine: number; items: Item[]; settings: Settings; email: boolean
  progress: { day: string; models: number; owned: number; in_domain: number; certified: number; todo: number }[]
}
interface Person { username: string; name: string | null; role: string; service: boolean; last_login: string | null; reviewed_at: string | null; reviewed_by: string | null; due: string | null; overdue: boolean }

const KINDS: Record<string, string> = {
  ownership: 'Owner, team or domain', suggestion: 'May be sensitive', sensitivity: 'Sensitive, not tagged', contract: 'Contract', consumer: 'Waits for a consumer',
  product: 'Data product', term: 'Glossary term', review: 'Review', access: 'Access', deprecated: 'Reads something deprecated',
}

export default function Todo() {
  const { projectId = '' } = useParams()
  const base = `/api/projects/${projectId}`
  const { data, error, reload } = useApi<TodoList>(`${base}/todo`)
  const { can, canProject } = useSession()
  const [tab, setTab] = useState<'mine' | 'nobody' | 'all' | null>(null)
  const [kind, setKind] = useState('')
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [people, setPeople] = useState(false)
  const [every, setEvery] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const bulk = useBulk(projectId, reload)
  const items = useMemo(() => data?.items ?? [], [data])
  if (!data) return <Pending error={error} />

  const view = tab ?? (data.mine ? 'mine' : 'all')
  const inTab = items.filter((i) => (view === 'mine' ? i.mine : view === 'nobody' ? i.nobodys : true))
  const kinds = [...new Set(inTab.map((i) => i.kind))]
  const shown = inTab.filter((i) => !kinds.includes(kind) || i.kind === kind)
  const rows = every ? shown : shown.slice(0, 50)
  const tables = new Set(shown.filter((i) => i.to.type === 'model').map((i) => i.to.id))
  const ticked = [...picked].filter((u) => tables.has(u))
  const link = (i: Item) => {
    const id = encodeURIComponent(i.to.id)
    const at: Record<string, string> = { model: `catalog/${id}`, contract: `contracts/${id}`, product: `products/${id}`, term: `glossary?term=${id}`, access: 'access' }
    return `/p/${projectId}/${at[i.to.type]}`
  }
  const act = async (what: () => Promise<unknown>, done: string) => {
    setErr(null); setNote(null)
    try { await what(); setNote(done); reload() } catch (e) { setErr((e as Error).message) }
  }
  const still = (i: Item) => act(() => api.post(`${base}/todo/review`, { what: i.review!.what, keys: [i.review!.key] }), `${i.name} is reviewed. It comes back in ${data.settings.review_days} days.`)
  const notSensitive = (i: Item) => act(() => api.post(`${base}/todo/not-sensitive`, { columns: Object.keys(i.columns!).map((column) => ({ unique_id: i.to.id, column })) }), `${i.name} is not suggested again. Governance lists what was waved away.`)
  const toggle = (uid: string) => setPicked((old) => { const next = new Set(old); if (!next.delete(uid)) next.add(uid); return next })
  const apply = async (fields: BulkFields) => {
    const ok = await bulk.save(ticked.map((uid) => ({ uid })), fields)
    if (ok) setPicked(new Set())
    return ok
  }
  const last = data.progress[data.progress.length - 1]
  const tiles: [string, (p: TodoList['progress'][number]) => number, boolean][] = [['Have an owner', (p) => p.owned, true], ['In a domain', (p) => p.in_domain, true], ['Certified', (p) => p.certified, true], ['Things to do', (p) => p.todo, false]]

  return (
    <>
      <div className="page-head">
        <div>
          <h1>To do</h1>
          <div className="sub">What governance asks of people in {data.environment}. An item goes away by itself once it is done, wherever that happens.</div>
        </div>
      </div>
      {last && (
        <div className="grid g4" style={{ marginBottom: 16 }}>
          {tiles.map(([label, get, share]) => (
            <div className="panel stat" key={label}>
              <div className="v">{get(last)}{share && <span className="sub"> of {last.models}</span>}</div>
              <div className="l">{label}</div>
              {data.progress.length > 1 && <div title={`Since ${day(data.progress[0].day)}`}><Spark values={data.progress.map(get)} /></div>}
            </div>
          ))}
        </div>
      )}
      <ErrorBox error={err} />
      {note && <div className="notice" style={{ marginBottom: 12 }} role="status">{note}</div>}
      {bulk.message}
      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="spread" style={{ marginBottom: 10, flexWrap: 'wrap', gap: 10 }}>
          <div className="seg" role="group" aria-label="Whose" style={{ flex: 'none' }}>
            {([['mine', 'Mine', data.mine], ['nobody', "Nobody's", items.filter((i) => i.nobodys).length], ['all', "Everyone's", items.length]] as const).map(([k, label, n]) => (
              <button key={k} className={view === k ? 'on' : ''} aria-pressed={view === k} onClick={() => setTab(k)}>{label} ({n})</button>
            ))}
          </div>
          {kinds.length > 1 && (
            <select aria-label="Kind" style={{ width: 'auto' }} value={kinds.includes(kind) ? kind : ''} onChange={(e) => setKind(e.target.value)}>
              <option value="">Every kind</option>
              {kinds.map((k) => <option key={k} value={k}>{KINDS[k] ?? k} ({inTab.filter((i) => i.kind === k).length})</option>)}
            </select>
          )}
        </div>
        {shown.length ? (
          <div className="table-wrap">
            <table className="todo-table">
              <thead><tr>
                {bulk.mode && <th style={{ width: 28 }}>{tables.size > 0 && <input type="checkbox" aria-label="Tick every table" checked={ticked.length === tables.size} onChange={() => setPicked(ticked.length === tables.size ? new Set() : new Set(tables))} />}</th>}
                <th>What</th><th>To do</th><th>Whose</th><th>By</th><th></th>
              </tr></thead>
              <tbody>
                {rows.map((i) => (
                  <tr key={i.id}>
                    {bulk.mode && <td>{i.to.type === 'model' && <input type="checkbox" aria-label={`Tick ${i.name}`} checked={picked.has(i.to.id)} onChange={() => toggle(i.to.id)} />}</td>}
                    <td><Link to={link(i)}>{i.name}</Link><div className="hint">{KINDS[i.kind] ?? i.kind}</div></td>
                    <td>{i.text}{i.columns && <div className="row" style={{ gap: 6, marginTop: 4 }}>{Object.entries(i.columns).map(([c, l]) => <span key={c}><span className="mono">{c}</span> <SensitivityBadge level={l} /></span>)}</div>}</td>
                    <td>{i.owner ?? i.steward ?? i.team ?? <span className="sub">{i.kind === 'access' ? 'Admins' : i.kind === 'term' || i.kind === 'review' ? 'Data stewards' : 'Nobody yet'}</span>}{i.domain && <div className="hint"><DomainLink projectId={projectId} name={i.domain} plain /></div>}</td>
                    <td>{i.due ? <span className={`badge ${i.level === 'bad' ? 'b-bad' : 'b-warn'}`}>{day(i.due)}</span> : i.level === 'bad' ? <span className="badge b-bad">now</span> : ''}</td>
                    <td>
                      <div className="row" style={{ gap: 6, justifyContent: 'flex-end' }}>
                        {i.columns && bulk.mode && <button disabled={bulk.busy} onClick={() => bulk.save([{ uid: i.to.id, columns: i.columns }])}>Tag</button>}
                        {i.kind === 'suggestion' && can('steward') && <button className="ghost" onClick={() => notSensitive(i)}>Not sensitive</button>}
                        {i.review && can('steward') && <button onClick={() => still(i)}>Still right</button>}
                        {i.review?.what === 'node' && bulk.mode && <button className="ghost" disabled={bulk.busy} onClick={() => bulk.save([{ uid: i.to.id }], { certification: 'draft' })}>Back to draft</button>}
                        {i.kind === 'access' && canProject('admin') && <button onClick={() => setPeople(true)}>Look at them</button>}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {rows.length < shown.length && <button className="ghost" style={{ marginTop: 8 }} onClick={() => setEvery(true)}>Show all {shown.length}</button>}
          </div>
        ) : <Empty>{view === 'mine' ? 'Nothing for you to do.' : view === 'nobody' ? 'Everything has somebody who looks after it.' : 'Nothing to do. Every rule passes.'}</Empty>}
      </div>
      <BulkBar projectId={projectId} count={ticked.length} bulk={bulk} onApply={apply} onClear={() => setPicked(new Set())} />
      {canProject('admin') && <Settings projectId={projectId} data={data} reload={reload} people={people} setPeople={setPeople} />}
    </>
  )
}

/** For admins: how often things are looked at again, the reminder, and who has access. */
function Settings({ projectId, data, reload, people, setPeople }: { projectId: string; data: TodoList; reload: () => void; people: boolean; setPeople: (on: boolean) => void }) {
  const base = `/api/projects/${projectId}`
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [told, setTold] = useState<{ who: string; name?: string; told: boolean; reason?: string | null; items: number }[] | null>(null)
  const put = async (patch: Partial<Settings>) => {
    setErr(null)
    try { await api.put(`${base}/governance/settings`, patch); reload() } catch (e) { setErr((e as Error).message) }
  }
  const remind = async () => {
    setErr(null); setBusy(true)
    try { setTold((await api.post<{ people: NonNullable<typeof told> }>(`${base}/todo/remind`, {})).people) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const every = (key: 'review_days' | 'access_review_days', label: string) => (
    <label className="row" style={{ gap: 8 }}>{label}
      <select aria-label={label} style={{ width: 'auto' }} value={data.settings[key]} onChange={(e) => put({ [key]: Number(e.target.value) })}>
        {[...new Set([0, 90, 180, 365, data.settings[key]])].sort((a, b) => a - b).map((d) => <option key={d} value={d}>{d === 0 ? 'never' : `every ${d} days`}</option>)}
      </select>
    </label>
  )
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h2>Reviews and reminders</h2>
      <div className="stack">
        {every('review_days', 'Look again at certified models, active products and approved terms')}
        {every('access_review_days', 'Look again at who has access')}
        <label className="row" style={{ gap: 8, flexWrap: 'nowrap', alignItems: 'flex-start' }}>
          <input type="checkbox" checked={data.settings.remind_weekly} onChange={(e) => put({ remind_weekly: e.target.checked })} />
          Email people their own open items once a week
        </label>
        {!data.email && <div className="hint">Email is not set up yet, so nobody is emailed. An admin of the install can do it under Settings, Email.</div>}
        {data.email && !data.settings.email_people && <div className="hint">Emailing people is turned off under Rules on the Governance page, so nobody is emailed.</div>}
        <div className="row">
          <button disabled={busy || !data.email || !data.settings.email_people} onClick={remind}>{busy ? 'Sending…' : 'Remind everyone now'}</button>
          <button onClick={() => setPeople(!people)} aria-expanded={people}>{people ? 'Hide who has access' : 'Review who has access'}</button>
        </div>
        <ErrorBox error={err} />
        {told && <div className="notice" role="status">{told.length ? told.map((t) => <div key={t.who}><b>{t.name || t.who}</b>: {t.items} {t.items === 1 ? 'item' : 'items'}, {t.told ? 'emailed' : `not emailed${t.reason ? ` (${t.reason})` : ''}`}</div>) : 'Nobody has open items, so nobody was emailed.'}</div>}
      </div>
      {people && <People projectId={projectId} onDone={reload} />}
    </div>
  )
}

function People({ projectId, onDone }: { projectId: string; onDone: () => void }) {
  const base = `/api/projects/${projectId}`
  const { data, error, reload } = useApi<Person[]>(`${base}/access/review`)
  const [err, setErr] = useState<string | null>(null)
  const confirm = async (names: string[]) => {
    setErr(null)
    try { await api.post(`${base}/todo/review`, { what: 'user', keys: names }); reload(); onDone() } catch (e) { setErr((e as Error).message) }
  }
  if (!data) return <Pending error={error} />
  const late = data.filter((p) => p.overdue)
  return (
    <div style={{ marginTop: 14 }}>
      <div className="spread">
        <h3>Who has access</h3>
        <span className="row">{late.length > 1 && <button onClick={() => confirm(late.map((p) => p.username))}>All {late.length} are still right</button>}<Link to={`/p/${projectId}/access`}>Change access</Link></span>
      </div>
      <ErrorBox error={err} />
      <div className="table-wrap">
        <table>
          <thead><tr><th>Person</th><th>Role</th><th>Last sign-in</th><th>Reviewed</th><th></th></tr></thead>
          <tbody>
            {data.map((p) => (
              <tr key={p.username}>
                <td>{p.name || p.username}{p.name && <div className="hint">{p.username}</div>}{p.service && <span className="badge">service account</span>}</td>
                <td>{p.role}</td>
                <td>{p.last_login ? day(p.last_login) : <span className="sub">never</span>}</td>
                <td>{p.reviewed_at ? <>{day(p.reviewed_at)}{p.reviewed_by && <div className="hint">by {p.reviewed_by}</div>}</> : <span className="sub">not yet</span>}{p.overdue && <span className="badge b-warn">due</span>}</td>
                <td><button aria-label={`${p.username} is still right`} onClick={() => confirm([p.username])}>Still right</button></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
