import { useMemo, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { api, type Environment, type Release } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import Markdown from '../components/Markdown'
import RollBackDialog, { RollbackState } from '../components/releases/RollBack'
import Sprints from '../components/releases/Sprints'
import { ActionBar, Button } from '../components/ui'

const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']

function ReleaseCard({ r, projectId, open, onToggle, onChanged }: { r: Release; projectId: string; open: boolean; onToggle: () => void; onChanged: () => void }) {
  const { can } = useSession()
  const [editing, setEditing] = useState(false)
  const [rolling, setRolling] = useState(false)
  const [title, setTitle] = useState(r.title)
  const [notes, setNotes] = useState(r.notes)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const changes = r.data.entries?.length ?? 0
  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true); setError(null)
    try { await fn(); setEditing(false); onChanged() } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="panel" id={`release-${r.id}`} style={{ marginBottom: 12 }}>
      <button type="button" className="rel-head" aria-expanded={open} onClick={onToggle}>
        <span className={'badge kind-badge ' + r.environment.kind}>{r.environment.name}</span>
        <b>{r.title}</b>
        {r.rollback?.state === 'done' && <span className="badge b-warn">Rolled back</span>}
        {r.rollback?.state === 'open' && <span className="badge">Roll back proposed</span>}
        <span className="hint">{changes} change{changes === 1 ? '' : 's'} · {fmtTime(r.released_at)}</span>
        <span aria-hidden>{open ? '▾' : '▸'}</span>
      </button>
      {open && (
        <div style={{ marginTop: 10 }}>
          <ErrorBox error={error} />
          {editing ? (
            <>
              <input aria-label="Release title" value={title} onChange={(e) => setTitle(e.target.value)} style={{ width: '100%', marginBottom: 8 }} />
              <textarea aria-label="Release notes (markdown)" className="mono" rows={16} value={notes} onChange={(e) => setNotes(e.target.value)} style={{ width: '100%' }} />
              <div className="row" style={{ marginTop: 8, gap: 8 }}>
                <Button variant="primary" disabled={busy} onClick={() => run(() => api.put(`/api/releases/${r.id}`, { title, notes }))}>Save</Button>
                <Button disabled={busy} onClick={() => { setEditing(false); setTitle(r.title); setNotes(r.notes) }}>Cancel</Button>
              </div>
            </>
          ) : (
            <>
              {r.rollback && <RollbackState r={r.rollback} />}
              <Markdown text={r.notes} projectId={projectId} />
              <div className="hint" style={{ marginTop: 8 }}>
                {r.from_sha ? <span className="mono">{r.from_sha.slice(0, 8)}</span> : 'start'} → <span className="mono">{r.to_sha.slice(0, 8)}</span>
                {r.edited && <> · edited{r.edited_by ? ` by ${r.edited_by}` : ''}</>}
              </div>
              {can('developer') && (
                <div className="row" style={{ marginTop: 8, gap: 8 }}>
                  <Button size="sm" onClick={() => setEditing(true)}>Edit notes</Button>
                  <Button size="sm" disabled={busy} title="Throw the edits away and write the notes again from the commits"
                    onClick={() => run(() => api.post(`/api/releases/${r.id}/regenerate`))}>{r.edited ? 'Discard my edits and write again' : 'Write again from commits'}</Button>
                  {r.from_sha && r.rollback?.state !== 'done' && <Button size="sm" icon="history" onClick={() => setRolling(true)}>Roll back</Button>}
                </div>
              )}
            </>
          )}
        </div>
      )}
      {rolling && <RollBackDialog r={r} projectId={projectId} onClose={() => setRolling(false)} onDone={onChanged} />}
    </div>
  )
}

function Calendar({ rels, month, setMonth, selected, onPick }: { rels: Release[]; month: Date; setMonth: (d: Date) => void; selected: number | null; onPick: (id: number) => void }) {
  const first = new Date(Date.UTC(month.getUTCFullYear(), month.getUTCMonth(), 1))
  const offset = (first.getUTCDay() + 6) % 7  // Monday first
  const count = new Date(Date.UTC(month.getUTCFullYear(), month.getUTCMonth() + 1, 0)).getUTCDate()
  const byDay = useMemo(() => {
    const m = new Map<string, Release[]>()
    for (const r of rels) { const k = r.released_at.slice(0, 10); m.set(k, [...(m.get(k) ?? []), r]) }
    return m
  }, [rels])
  const cells = Array.from({ length: Math.ceil((offset + count) / 7) * 7 }, (_, i) => i - offset + 1)
  const label = first.toLocaleDateString(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' })
  const shift = (n: number) => setMonth(new Date(Date.UTC(month.getUTCFullYear(), month.getUTCMonth() + n, 1)))
  const today = new Date().toISOString().slice(0, 10)
  return (
    <div className="panel">
      <div className="row" style={{ alignItems: 'center', gap: 8, marginBottom: 8 }}>
        <Button size="sm" aria-label="Previous month" onClick={() => shift(-1)}>‹</Button>
        <b style={{ minWidth: 150, textAlign: 'center' }}>{label}</b>
        <Button size="sm" aria-label="Next month" onClick={() => shift(1)}>›</Button>
        <Button size="sm" onClick={() => setMonth(new Date())}>Today</Button>
        <span className="hint" style={{ marginLeft: 'auto' }}>Times are UTC</span>
      </div>
      <div className="cal">
        {DAYS.map((d) => <div key={d} className="cal-h">{d}</div>)}
        {cells.map((n, i) => {
          if (n < 1 || n > count) return <div key={i} className="cal-c off" />
          const key = `${first.getUTCFullYear()}-${String(first.getUTCMonth() + 1).padStart(2, '0')}-${String(n).padStart(2, '0')}`
          const items = byDay.get(key) ?? []
          return (
            <div key={i} className={'cal-c' + (key === today ? ' today' : '')}>
              <div className="cal-n">{n}</div>
              {items.slice(0, 3).map((r) => (
                <button key={r.id} className={'cal-chip ' + r.environment.kind + (selected === r.id ? ' on' : '')} title={r.title} onClick={() => onPick(r.id)}>
                  {r.environment.name} · {r.data.entries?.length ?? 0}
                </button>
              ))}
              {items.length > 3 && <div className="hint">+{items.length - 3} more</div>}
            </div>
          )
        })}
      </div>
    </div>
  )
}

export default function Releases() {
  const { projectId } = useParams()
  const { can } = useSession()
  const [params, setParams] = useSearchParams()
  const env = params.get('env') ?? ''
  const view = ['calendar', 'sprints'].includes(params.get('view') ?? '') ? params.get('view') : 'list'
  const [open, setOpen] = useState<number | null>(null)
  const [month, setMonth] = useState(() => new Date())
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState<string | null>(null)
  const { data: envs } = useApi<Environment[]>(`/api/projects/${projectId}/environments`)
  const { data: rels, error, reload } = useApi<Release[]>(`/api/projects/${projectId}/releases?limit=500${env ? `&environment_id=${env}` : ''}`, [env])
  const deployEnvs = (envs ?? []).filter((e) => e.kind !== 'development')
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p, { replace: true }) }
  const backfill = async () => {
    setBusy(true); setMsg(null)
    try {
      let made = 0
      for (const e of env ? deployEnvs.filter((x) => String(x.id) === env) : deployEnvs) made += (await api.post<{ created: number }>(`/api/projects/${projectId}/releases/backfill`, { environment_id: e.id, count: 10 })).created
      setMsg(made ? `Wrote notes for ${made} earlier release${made === 1 ? '' : 's'}.` : 'There was no earlier history to write notes for.')
      reload()
    } catch (e) { setMsg((e as Error).message) } finally { setBusy(false) }
  }
  const pickInCalendar = (id: number) => setOpen(open === id ? null : id)
  const selectedRel = rels?.find((r) => r.id === open) ?? null

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Releases</h1>
          <div className="sub">Written for you each time new code reaches Staging or Production: which pull requests went out, who wrote them, and which models, seeds, pipelines and jobs changed. A sprint release joins the ones of a period into one.</div>
        </div>
        <ActionBar>
          {view !== 'sprints' && <select aria-label="Environment" value={env} onChange={(e) => set('env', e.target.value)}>
            <option value="">All environments</option>
            {deployEnvs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
          </select>}
          <div className="seg" role="group" aria-label="View">
            <button className={view === 'list' ? 'on' : ''} onClick={() => set('view', '')}>List</button>
            <button className={view === 'calendar' ? 'on' : ''} onClick={() => set('view', 'calendar')}>Calendar</button>
            <button className={view === 'sprints' ? 'on' : ''} onClick={() => set('view', 'sprints')}>Sprints</button>
          </div>
          {view !== 'sprints' && <Button icon="download" href={`/api/projects/${projectId}/releases/changelog${env ? `?environment_id=${env}` : ''}`} download="changelog.md">Changelog</Button>}
        </ActionBar>
      </div>
      {view === 'sprints' ? envs && <Sprints projectId={projectId!} envs={deployEnvs} /> : <>
      <ErrorBox error={error} />
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      {!rels ? !error && <Loading /> : !rels.length ? (
        <Empty>
          <div>No releases yet. A release is written each time a pull request is merged into Staging or Production, so the first one appears with the next merge.</div>
          {can('developer') && deployEnvs.length > 0 && <div style={{ marginTop: 10 }}><Button disabled={busy} onClick={backfill}>Write notes for recent history</Button></div>}
        </Empty>
      ) : view === 'calendar' ? (
        <>
          <Calendar rels={rels ?? []} month={month} setMonth={setMonth} selected={open} onPick={pickInCalendar} />
          {selectedRel && <div style={{ marginTop: 12 }}><ReleaseCard r={selectedRel} projectId={projectId!} open onToggle={() => setOpen(null)} onChanged={reload} /></div>}
        </>
      ) : (
        (rels ?? []).map((r) => <ReleaseCard key={r.id} r={r} projectId={projectId!} open={open === r.id} onToggle={() => setOpen(open === r.id ? null : r.id)} onChanged={reload} />)
      )}
      </>}
    </>
  )
}
