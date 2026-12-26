import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, qs, type Environment, type SprintChange, type SprintRelease } from '../../api'
import { useSession } from '../auth'
import { Empty, ErrorBox, fmtDay, fmtTime, Loading, useApi } from '../common'
import { askConfirm } from '../confirm'
import Markdown from '../Markdown'
import { Button } from '../ui'
import Dialog from './Dialog'

const iso = (d: Date) => d.toISOString().slice(0, 10)
const plus = (day: string, n: number) => { const d = new Date(`${day}T00:00:00Z`); d.setUTCDate(d.getUTCDate() + n); return iso(d) }
const days = (a: string, b: string) => Math.round((Date.parse(b) - Date.parse(a)) / 86400000)
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`

/** The next sprint as the last one suggests it: the number after it, the same length, starting the day after. */
function nextSprint(last?: SprintRelease) {
  const today = iso(new Date())
  if (!last) return { name: 'Sprint 1', from: plus(today, -13), to: today }
  const from = plus(last.ends_on, 1)
  return { name: last.name.replace(/\d+(?!.*\d)/, (n) => String(Number(n) + 1)), from, to: plus(from, days(last.starts_on, last.ends_on)) }
}

function SprintForm({ projectId, envs, last, sprint, onClose, onSaved }: {
  projectId: string; envs: Environment[]; last?: SprintRelease; sprint?: SprintRelease; onClose: () => void; onSaved: (s: SprintRelease) => void
}) {
  const [next] = useState(() => nextSprint(last))
  const [name, setName] = useState(sprint?.name ?? next.name)
  const [from, setFrom] = useState(sprint?.starts_on ?? next.from)
  const [to, setTo] = useState(sprint?.ends_on ?? next.to)
  const [env, setEnv] = useState(String(sprint?.environment_id ?? last?.environment_id ?? envs.find((e) => e.kind === 'production')?.id ?? envs[0]?.id ?? ''))
  const [out, setOut] = useState<Set<string>>(new Set(sprint?.data.left_out ?? []))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const base = `/api/projects/${projectId}/releases/sprints`
  const { data: found, error: findError, loading } = useApi<{ changes: SprintChange[]; releases: number }>(from && to && env ? `${base}/changes${qs({ environment_id: env, starts_on: from, ends_on: to })}` : null)
  const envName = envs.find((e) => String(e.id) === env)?.name ?? 'Production'
  const toggle = (key: string) => setOut((old) => { const s = new Set(old); if (!s.delete(key)) s.add(key); return s })
  const save = async () => {
    if (sprint?.edited && !(await askConfirm('This writes the notes again, so your edits to the text are lost.', 'Write again'))) return
    setBusy(true); setError(null)
    const body = { name, starts_on: from, ends_on: to, leave_out: [...out] }
    try { onSaved(sprint ? await api.put<SprintRelease>(`${base}/${sprint.id}`, { ...body, rewrite: true }) : await api.post<SprintRelease>(base, { ...body, environment_id: Number(env) })) }
    catch (e) { setError((e as Error).message); setBusy(false) }
  }
  return (
    <Dialog title={sprint ? `Dates and changes of ${sprint.name}` : 'New sprint release'} onClose={onClose}>
      <ErrorBox error={error ?? findError} />
      <div className="field"><label htmlFor="sprint-name">Name</label><input id="sprint-name" value={name} onChange={(e) => setName(e.target.value)} /></div>
      <div className="sprint-dates">
        <div className="field"><label htmlFor="sprint-from">First day</label><input id="sprint-from" type="date" value={from} onChange={(e) => setFrom(e.target.value)} /></div>
        <div className="field"><label htmlFor="sprint-to">Last day</label><input id="sprint-to" type="date" value={to} onChange={(e) => setTo(e.target.value)} /></div>
      </div>
      {!sprint && envs.length > 1 && (
        <div className="field"><label htmlFor="sprint-env">What reached</label>
          <select id="sprint-env" value={env} onChange={(e) => setEnv(e.target.value)}>{envs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}</select></div>
      )}
      <fieldset className="sprint-changes" aria-busy={loading}>
        <legend>Changes to include</legend>
        {!found ? !findError && <Loading /> : !found.changes.length
          ? <p className="hint">Nothing reached {envName} in these days{to >= iso(new Date()) ? ' yet. New releases are added as they go out.' : '.'}</p>
          : found.changes.map((c) => (
            <label key={c.key}><input type="checkbox" checked={!out.has(c.key)} onChange={() => toggle(c.key)} />
              <span>{c.title}<small>{c.pr ? `#${c.pr} · ` : ''}{fmtDay(c.released_at.slice(0, 10))}{c.kind === 'Rolled back' ? ' · rolled back' : ''}</small></span></label>
          ))}
      </fieldset>
      <div className="rb-actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="primary" disabled={busy || !name.trim() || !from || !to || !env} onClick={save}>{busy ? 'Writing…' : 'Write the notes'}</Button>
      </div>
    </Dialog>
  )
}

interface Channel { id: number; name: string; kind: string }
const NEWS = ['slack', 'teams', 'email', 'webhook']

function ShareDialog({ projectId, s, onClose, onShared }: { projectId: string; s: SprintRelease; onClose: () => void; onShared: () => void }) {
  const { data, error: loadError } = useApi<Channel[]>(`/api/projects/${projectId}/alert-channels`)
  const channels = (data ?? []).filter((c) => NEWS.includes(c.kind))
  const [picked, setPicked] = useState<number[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [results, setResults] = useState<{ channel: string; ok: boolean; error: string | null }[] | null>(null)
  const share = async () => {
    setBusy(true); setError(null)
    try {
      setResults((await api.post<{ results: { channel: string; ok: boolean; error: string | null }[] }>(`/api/projects/${projectId}/releases/sprints/${s.id}/share`, { channel_ids: picked })).results)
      onShared()
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Dialog title={`Share ${s.name}`} onClose={onClose}>
      <ErrorBox error={error ?? loadError} />
      {results ? (
        <>
          <ul className="rb-pulls">{results.map((r) => <li key={r.channel}>{r.ok ? `Sent to ${r.channel}.` : `${r.channel} did not get it: ${r.error}`}</li>)}</ul>
          <div className="rb-actions"><Button variant="primary" onClick={onClose}>Done</Button></div>
        </>
      ) : !data ? !loadError && <Loading /> : !channels.length ? (
        <p>There is no Slack, Teams or email channel yet. An admin can add one under <Link to={`/p/${projectId}/alerts`}>Alerts</Link>.</p>
      ) : (
        <>
          <p>Sends the notes as they are now, with a link to this page.</p>
          <fieldset className="sprint-changes"><legend>Channels</legend>
            {channels.map((c) => (
              <label key={c.id}><input type="checkbox" checked={picked.includes(c.id)} onChange={() => setPicked((p) => p.includes(c.id) ? p.filter((x) => x !== c.id) : [...p, c.id])} />
                <span>{c.name}<small>{{ slack: 'Slack', teams: 'Teams', email: 'Email', webhook: 'Webhook' }[c.kind]}</small></span></label>
            ))}
          </fieldset>
          <div className="rb-actions"><Button onClick={onClose}>Cancel</Button><Button variant="primary" disabled={busy || !picked.length} onClick={share}>{busy ? 'Sending…' : 'Send'}</Button></div>
        </>
      )}
    </Dialog>
  )
}

/** What is in the environment below and has not gone out, as of now. */
function Waiting({ projectId, s }: { projectId: string; s: SprintRelease }) {
  const { data, error } = useApi<{ environment: string | null; changes: { title: string; pr: number | null; author: string }[] }>(`/api/projects/${projectId}/releases/waiting?environment_id=${s.environment_id}`)
  if (error) return <p className="hint">What is still waiting could not be read: {error}</p>
  if (!data?.environment) return null
  return (
    <div className="sprint-waiting">
      <h3>Still in {data.environment}</h3>
      {data.changes.length ? <ul>{data.changes.map((c) => <li key={c.pr ?? c.title}>{c.title}{c.pr ? ` (#${c.pr})` : ''}</li>)}</ul> : <p className="hint">Nothing is waiting. {s.environment?.name} has everything.</p>}
      <p className="hint">As of now, and not part of the notes. <Link to={`/p/${projectId}/deploy`}>Go to Deploy</Link></p>
    </div>
  )
}

function SprintCard({ s, projectId, envs, open, onToggle, onChanged }: { s: SprintRelease; projectId: string; envs: Environment[]; open: boolean; onToggle: () => void; onChanged: () => void }) {
  const { can } = useSession()
  const [mode, setMode] = useState<'edit' | 'dates' | 'share' | null>(null)
  const [name, setName] = useState(s.name)
  const [notes, setNotes] = useState(s.notes)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const url = `/api/projects/${projectId}/releases/sprints/${s.id}`
  const included = s.data.changes.length - s.data.left_out.length
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(null)
    try { await fn(); setMode(null); onChanged() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const edit = () => { setName(s.name); setNotes(s.notes); setMode('edit') }
  const remove = async () => { if (await askConfirm(`Delete ${s.name}? The releases it was written from stay.`, 'Delete')) await run(() => api.del(url)) }
  return (
    <div className="panel" style={{ marginBottom: 12 }}>
      <button type="button" className="rel-head" aria-expanded={open} onClick={onToggle}>
        <b>{s.name}</b>
        <span className="hint">{fmtDay(s.starts_on)} to {fmtDay(s.ends_on)} · {s.environment?.name} · {plural(included, 'change')}</span>
        <span aria-hidden>{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <div style={{ marginTop: 10 }}>
          <ErrorBox error={error} />
          {s.edited && s.missing > 0 && mode !== 'edit' && (
            <div className="notice" style={{ marginBottom: 10 }}>{plural(s.missing, 'newer release')} in this period {s.missing === 1 ? 'is' : 'are'} not in the text, because it was edited. Add {s.missing === 1 ? 'it' : 'them'} by hand, or write the notes again under Dates and changes.</div>
          )}
          {mode === 'edit' ? (
            <>
              <input aria-label="Sprint release name" value={name} onChange={(e) => setName(e.target.value)} style={{ width: '100%', marginBottom: 8 }} />
              <textarea aria-label="Sprint release notes (markdown)" className="mono" rows={18} value={notes} onChange={(e) => setNotes(e.target.value)} style={{ width: '100%' }} />
              <div className="row" style={{ marginTop: 8, gap: 8 }}>
                <Button variant="primary" disabled={busy || !name.trim()} onClick={() => run(() => api.put(url, { name, notes }))}>Save</Button>
                <Button disabled={busy} onClick={() => setMode(null)}>Cancel</Button>
              </div>
            </>
          ) : (
            <>
              <Markdown text={s.notes} projectId={projectId} />
              {(s.edited || s.shared_at) && <div className="hint" style={{ marginTop: 8 }}>{[s.edited && `Edited${s.edited_by ? ` by ${s.edited_by}` : ''}`, s.shared_at && `Shared ${fmtTime(s.shared_at)}`].filter(Boolean).join(' · ')}</div>}
              <div className="row" style={{ marginTop: 10, gap: 8 }}>
                {can('developer') && <Button size="sm" variant="primary" onClick={() => setMode('share')}>Share</Button>}
                {can('developer') && <Button size="sm" onClick={edit}>Edit notes</Button>}
                {can('developer') && <Button size="sm" onClick={() => setMode('dates')}>Dates and changes</Button>}
                <Button size="sm" icon="download" href={`${url}/notes.md`} download="release.md">Download</Button>
                {can('developer') && <Button size="sm" variant="ghost" disabled={busy} onClick={remove}>Delete</Button>}
              </div>
              <Waiting projectId={projectId} s={s} />
            </>
          )}
        </div>
      )}
      {mode === 'dates' && <SprintForm projectId={projectId} envs={envs} sprint={s} onClose={() => setMode(null)} onSaved={() => { setMode(null); onChanged() }} />}
      {mode === 'share' && <ShareDialog projectId={projectId} s={s} onClose={() => setMode(null)} onShared={onChanged} />}
    </div>
  )
}

export default function Sprints({ projectId, envs }: { projectId: string; envs: Environment[] }) {
  const { can } = useSession()
  const [params, setParams] = useSearchParams()
  const [creating, setCreating] = useState(false)
  const { data, error, reload } = useApi<SprintRelease[]>(`/api/projects/${projectId}/releases/sprints`)
  const open = Number(params.get('sprint')) || null
  const setOpen = (id: number | null) => { const p = new URLSearchParams(params); if (id) p.set('sprint', String(id)); else p.delete('sprint'); setParams(p, { replace: true }) }
  const add = can('developer') && envs.length > 0 && <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>New sprint release</Button>
  return (
    <>
      <ErrorBox error={error} />
      {!data ? !error && <Loading /> : !data.length ? (
        <Empty>
          <div>No sprint releases yet. Pick the days of a sprint, and Eltmo joins everything that reached Production in them into one set of notes you can edit and share.</div>
          <div style={{ marginTop: 10 }}>{add}</div>
        </Empty>
      ) : (
        <>
          <div style={{ marginBottom: 12 }}>{add}</div>
          {data.map((s) => <SprintCard key={s.id} s={s} projectId={projectId} envs={envs} open={open === s.id} onToggle={() => setOpen(open === s.id ? null : s.id)} onChanged={reload} />)}
        </>
      )}
      {creating && <SprintForm projectId={projectId} envs={envs} last={data?.[0]} onClose={() => setCreating(false)} onSaved={(s) => { setCreating(false); setOpen(s.id); reload() }} />}
    </>
  )
}
