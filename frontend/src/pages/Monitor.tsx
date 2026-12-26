import { Fragment, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api, qs } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, NeedsArtifacts, TypeBadge, fmtTime, healthDot, useApi, Loading } from '../components/common'
import Icon from '../components/Icon'
import { ActionBar } from '../components/ui'


interface Signal { key: string; label: string; state: string; detail: string; category: string }
interface Ref { unique_id: string; name: string; resource_type: string }
interface TimelineEntry { at: string; actor: string | null; kind: string; text: string }
type Level = 'sev1' | 'sev2' | 'sev3'
interface Issue {
  key: string; kind: 'entity' | 'job' | 'schema' | 'target'; title: string; unique_id: string | null; resource_type: string
  severity: 'failing' | 'warning'; state: 'open' | 'acknowledged'; signals: Signal[]; reason: string; hint?: string | null
  level: Level; level_overridden: boolean; status: 'open' | 'investigating' | 'mitigated'
  paged_at: string | null; escalated_at: string | null; timeline: TimelineEntry[]
  owner: string | null; team: string | null; since: string; hours: number | null
  run_id: number | null; job_run_id?: number; job_id?: number; attempts?: number
  jobs: { id: number; name: string; job_run_id: number }[]
  impact: { total: number; exposures: number; dashboards: number; failing: number; examples: Ref[] } | null
  assignee: string | null; assigned_by: string | null; acknowledged_by: string | null; acknowledged_at: string | null; note: string | null
}
interface Monitor {
  built: boolean; environment: string; issues: Issue[]
  counts: { open: number; acknowledged: number; failing: number; warning: number; unassigned: number; unowned: number; sev1: number; mitigated: number }
  stats: { days: number; resolved: number; mtta_hours: number | null; mttr_hours: number | null }
  on_call: Schedule[]
  resolved: { key: string; title: string; first_seen: string; resolved_at: string; assignee: string | null }[]
}
interface Person { username: string; name: string }
interface Schedule {
  id: number; name: string; match: { teams?: string[]; domains?: string[] }; members: string[]; rotation_days: number
  start_date: string; escalate_minutes: number; channel_ids: number[]; on_call: string | null; next: string | null
}
interface Channel { id: number; name: string; kind: string }

const LEVEL_BADGE: Record<Level, string> = { sev1: 'b-bad', sev2: 'b-warn', sev3: '' }
const STATUS_LABEL = { open: 'Open', investigating: 'Investigating', mitigated: 'Mitigated' }

const LABEL: Record<string, string> = { dlt_pipeline: 'dlt pipeline', bi_dashboard: 'dashboard', exposure: 'exposure', job: 'job', quality_target: 'target' }

export const age = (hours: number | null) => {
  if (hours == null) return '–'
  if (hours < 1) return 'under an hour'
  if (hours < 48) return `${Math.round(hours)} h`
  return `${Math.round(hours / 24)} days`
}

const where = (projectId: string, e: { unique_id: string | null; resource_type: string }) =>
  e.resource_type === 'dlt_pipeline' ? `/p/${projectId}/ingest`
    : e.resource_type === 'quality_target' ? `/p/${projectId}/data-quality?tab=targets`
    : e.resource_type === 'bi_dashboard' ? `/p/${projectId}/dashboards`
    : `/p/${projectId}/catalog/${encodeURIComponent(e.unique_id ?? '')}`

export default function MonitorPage() {
  const { projectId } = useParams()
  const { user, can } = useSession()
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') === 'oncall' ? 'oncall' : 'issues'
  const { data, error, reload } = useApi<Monitor>(`/api/projects/${projectId}/monitor`)
  const people = useApi<Person[]>(`/api/projects/${projectId}/monitor/people`)
  const [show, setShow] = useState<'active' | 'open' | 'acknowledged' | 'all'>('active')
  const [sev, setSev] = useState('')
  const [mine, setMine] = useState(false)
  const [text, setText] = useState('')
  const [openKey, setOpenKey] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const canAct = can('developer')

  const act = async (key: string, action: string, extra: { assignee?: string; note?: string; level?: string } = {}) => {
    setErr(null)
    try {
      await api.post(`/api/projects/${projectId}/monitor/action`, { key, action, ...extra })
      reload()
    } catch (e) {
      setErr((e as Error).message)
    }
  }

  const rows = (data?.issues ?? []).filter((i) =>
    (show === 'all' || (show === 'active' ? true : i.state === show))
    && (!sev || i.severity === sev)
    && (!mine || i.assignee === user.username || (!i.assignee && i.owner === user.username))
    && (!text || `${i.title} ${i.owner ?? ''} ${i.team ?? ''} ${i.assignee ?? ''}`.toLowerCase().includes(text.toLowerCase())))

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Issues</h1>
          <div className="sub">Everything that is broken right now{data?.environment ? ` in ${data.environment}` : ''}: failed jobs, tests, freshness, contracts and anomaly monitors, one row per model.</div>
        </div>
        <ActionBar><button onClick={reload} title="Check again"><Icon name="refresh" size={14} /> Refresh</button></ActionBar>
      </div>
      <div className="tabs">
        <button className={tab === 'issues' ? 'on' : ''} onClick={() => setParams({})}>Issues{data?.built ? ` (${data.issues.length})` : ''}</button>
        <button className={tab === 'oncall' ? 'on' : ''} onClick={() => setParams({ tab: 'oncall' })}>On-call{data?.on_call?.length ? ` (${data.on_call.length})` : ''}</button>
      </div>
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {tab === 'oncall' && data && <OnCallTab projectId={projectId!} schedules={data.on_call ?? []} people={people.data ?? []} canEdit={can('admin')} reload={reload} />}
      {tab === 'issues' && data && !data.built && <NeedsArtifacts projectId={Number(projectId)} />}
      {tab === 'issues' && data?.built && (
        <>
          <div className="grid g4" style={{ marginBottom: 16 }}>
            <div className="panel stat"><div className="v"><span className="dot bad" /> {data.counts.failing}</div><div className="l">Failing{data.counts.sev1 > 0 ? ` · ${data.counts.sev1} SEV1` : ''}</div></div>
            <div className="panel stat"><div className="v"><span className="dot warn" /> {data.counts.warning}</div><div className="l">Warning</div></div>
            <div className="panel stat"><div className="v">{data.counts.unassigned}</div><div className="l">Nobody has picked up{data.counts.unowned > 0 ? ` · ${data.counts.unowned} with no owner` : ''}</div></div>
            <div className="panel stat" title={`Over the ${data.stats.resolved} issues that closed in the last ${data.stats.days} days`}>
              <div className="v">{data.stats.mttr_hours == null ? '–' : age(data.stats.mttr_hours)}</div>
              <div className="l">Time to resolve{data.stats.mtta_hours != null ? ` · ${age(data.stats.mtta_hours)} to acknowledge` : ''} ({data.stats.days} days)</div>
            </div>
          </div>
          <div className="toolbar">
            <input placeholder="Search model, owner, person" value={text} onChange={(e) => setText(e.target.value)} />
            <select value={show} onChange={(e) => setShow(e.target.value as typeof show)}>
              <option value="active">Open and acknowledged</option><option value="open">Not acknowledged ({data.counts.open})</option>
              <option value="acknowledged">Acknowledged ({data.counts.acknowledged}{data.counts.mitigated ? `, ${data.counts.mitigated} mitigated` : ''})</option>
            </select>
            <select value={sev} onChange={(e) => setSev(e.target.value)}>
              <option value="">Failing and warning</option><option value="failing">Failing only</option><option value="warning">Warning only</option>
            </select>
            <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={mine} onChange={(e) => setMine(e.target.checked)} /> Mine</label>
            <span className="sub">{rows.length} of {data.issues.length}</span>
          </div>
          <div className="table-wrap">
            <table>
              <thead><tr><th>Issue</th><th>What is wrong</th><th>Owner</th><th>Failing for</th><th>Affects</th><th>Who has it</th></tr></thead>
              <tbody>
                {rows.map((i) => (
                  <IssueRows key={i.key} i={i} projectId={projectId!} open={openKey === i.key} toggle={() => setOpenKey(openKey === i.key ? null : i.key)}
                    people={people.data ?? []} canAct={canAct} act={act} />
                ))}
              </tbody>
            </table>
            {rows.length === 0 && (
              <Empty>{data.issues.length === 0 ? 'Nothing is broken. Failed runs, tests, freshness, contracts and monitors all pass.' : 'No issue matches these filters.'}</Empty>
            )}
          </div>
          {data.resolved.length > 0 && (
            <>
              <h3 style={{ marginTop: 24 }}>Resolved in the last 7 days</h3>
              <div className="table-wrap">
                <table>
                  <thead><tr><th>Issue</th><th>Started</th><th>Resolved</th><th>Was with</th></tr></thead>
                  <tbody>
                    {data.resolved.map((r) => (
                      <tr key={r.key}><td>{r.title}</td><td className="sub">{fmtTime(r.first_seen)}</td><td className="sub">{fmtTime(r.resolved_at)}</td><td className="sub">{r.assignee ?? '–'}</td></tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </>
      )}
    </>
  )
}

function IssueRows({ i, projectId, open, toggle, people, canAct, act }: {
  i: Issue; projectId: string; open: boolean; toggle: () => void; people: Person[]; canAct: boolean
  act: (key: string, action: string, extra?: { assignee?: string; note?: string; level?: string }) => Promise<void>
}) {
  const [note, setNote] = useState(i.note ?? '')
  const impact = i.impact
  return (
    <>
      <tr style={i.state === 'acknowledged' ? { opacity: 0.75 } : undefined}>
        <td>
          <span className={healthDot({ status: i.severity })} />{' '}
          <span className={`badge ${LEVEL_BADGE[i.level]}`} title={i.level_overridden ? 'Severity set by hand' : 'Severity worked out from what the issue reaches'}>{i.level.toUpperCase()}</span>{' '}
          {i.kind === 'job' ? <Link to={`/p/${projectId}/jobs/runs/${i.job_run_id}`}><b>{i.title}</b></Link>
            : <Link to={where(projectId, i)}><b>{i.title}</b></Link>}{' '}
          <TypeBadge value={LABEL[i.resource_type] ?? i.resource_type} />
        </td>
        <td>
          <button className="bare" onClick={toggle} title="Show details">
            {i.signals.map((s) => <span key={s.key} className={`badge ${s.state === 'fail' ? 'b-bad' : 'b-warn'}`} style={{ marginRight: 4 }}>{s.category}</span>)}
            <span className="sub"> {open ? 'Hide' : 'Details'}</span>
          </button>
        </td>
        <td>{i.owner ? <>{i.owner}{i.team && <span className="sub"> · {i.team}</span>}</> : <span className="sub">No owner</span>}</td>
        <td title={`Since ${fmtTime(i.since)}`}>{age(i.hours)}{i.attempts && i.attempts > 1 ? <span className="sub"> · {i.attempts} runs in a row</span> : null}</td>
        <td>{impact && impact.total > 0
          ? <span title={impact.examples.map((e) => e.name).join(', ')}>{impact.total} downstream{impact.dashboards + impact.exposures > 0 && <span className="sub"> · {impact.dashboards + impact.exposures} dashboard/exposure</span>}</span>
          : <span className="sub">Nothing downstream</span>}</td>
        <td>
          {canAct ? (
            <div className="row" style={{ gap: 6 }}>
              <select value={i.assignee ?? ''} onChange={(e) => act(i.key, 'assign', { assignee: e.target.value })} title="Assign to">
                <option value="">Unassigned</option>
                {people.map((p) => <option key={p.username} value={p.username}>{p.name}</option>)}
              </select>
              {i.status === 'open' && <button onClick={() => act(i.key, 'acknowledge')}>Acknowledge</button>}
              {i.status === 'investigating' && <button onClick={() => act(i.key, 'mitigate')} title="A fix or workaround is in, still watching">Mitigated</button>}
              {i.status !== 'open' && <button onClick={() => act(i.key, 'reopen')} title={`${STATUS_LABEL[i.status]}, acknowledged by ${i.acknowledged_by} ${fmtTime(i.acknowledged_at)}`}>Reopen</button>}
            </div>
          ) : (
            <span className="sub">{i.assignee ? `Assigned to ${i.assignee}` : i.state === 'acknowledged' ? `${STATUS_LABEL[i.status]} (${i.acknowledged_by})` : 'Open'}</span>
          )}
          {(i.escalated_at || i.status !== 'open') && (
            <div className="sub">{i.escalated_at ? 'Escalated · ' : ''}{STATUS_LABEL[i.status]}</div>
          )}
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={6} style={{ background: 'var(--bg)' }}>
            <div className="grid g2">
              <div>
                {i.signals.map((s) => <p key={s.key} style={{ margin: '0 0 6px' }}><span className={s.state === 'fail' ? 'dot bad' : 'dot warn'} /> <b>{s.label}</b>: {s.detail}</p>)}
                {i.hint && <p className="hint">{i.hint}</p>}
                <p className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
                  {i.run_id && <Link to={`/p/${projectId}/runs/${i.run_id}`}>Latest failing run</Link>}
                  {i.job_run_id && <Link to={`/p/${projectId}/jobs/runs/${i.job_run_id}`}>Latest job run</Link>}
                  {i.jobs.map((j) => <Link key={j.job_run_id} to={`/p/${projectId}/jobs/runs/${j.job_run_id}`}>Failed in job {j.name}</Link>)}
                  {i.unique_id && <Link to={`/p/${projectId}/lineage${qs({ focus: i.unique_id })}`}>Lineage</Link>}
                </p>
              </div>
              <div>
                {impact && impact.total > 0 && (
                  <p><b>Downstream</b>: {impact.examples.map((e) => e.name).join(', ')}{impact.total > impact.examples.length ? ` and ${impact.total - impact.examples.length} more` : ''}</p>
                )}
                {canAct && (
                  <p className="row" style={{ gap: 6 }}>
                    <span className="sub">Severity</span>
                    <select value={i.level_overridden ? i.level : 'auto'} onChange={(e) => act(i.key, 'severity', { level: e.target.value })}>
                      <option value="auto">Automatic ({i.level_overridden ? 'overridden' : i.level.toUpperCase()})</option>
                      <option value="sev1">SEV1: reaches dashboards</option><option value="sev2">SEV2: failing</option><option value="sev3">SEV3: warning</option>
                    </select>
                  </p>
                )}
                {i.paged_at && <p className="sub">Paged {fmtTime(i.paged_at)}{i.escalated_at ? `, escalated ${fmtTime(i.escalated_at)}` : ''}</p>}
                {i.timeline.length > 0 && (
                  <div style={{ marginBottom: 8 }}>
                    <b>Timeline</b>
                    <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>
                      {i.timeline.map((t, n) => <li key={n} className="sub"><span title={t.at}>{fmtTime(t.at)}</span> · {t.text}{t.actor && t.kind !== 'paged' ? ` (${t.actor})` : ''}</li>)}
                    </ul>
                  </div>
                )}
                {i.assignee && <p className="sub">Assigned to {i.assignee}{i.assigned_by && i.assigned_by !== i.assignee ? ` by ${i.assigned_by}` : ''}</p>}
                {i.acknowledged_by && <p className="sub">Acknowledged by {i.acknowledged_by}, {fmtTime(i.acknowledged_at)}</p>}
                {canAct ? (
                  <div className="row" style={{ gap: 6 }}>
                    <input style={{ flex: 1 }} placeholder="Add a note for the team" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
                    <button onClick={() => act(i.key, 'note', { note })} disabled={note === (i.note ?? '')}>Save note</button>
                  </div>
                ) : i.note && <p>{i.note}</p>}
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}


const today = () => new Date().toISOString().slice(0, 10)
const csv = (v: string) => v.split(',').map((x) => x.trim()).filter(Boolean)

/** Rotations that decide who is on call for an issue, who is paged and how long before it escalates. */
function OnCallTab({ projectId, schedules, people, canEdit, reload }: { projectId: string; schedules: Schedule[]; people: Person[]; canEdit: boolean; reload: () => void }) {
  const [editing, setEditing] = useState<number | 'new' | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const alerts = useApi<{ channels: Channel[] }>(`/api/projects/${projectId}/alerts`)
  const remove = async (s: Schedule) => {
    if (!window.confirm(`Delete the schedule ${s.name}? Issues already assigned keep their assignee.`)) return
    try { await api.del(`/api/projects/${projectId}/monitor/oncall/${s.id}`); reload() } catch (e) { setErr((e as Error).message) }
  }
  const chName = (id: number) => alerts.data?.channels.find((c) => c.id === id)?.name ?? `#${id}`
  return (
    <>
      <p className="sub">When a failing issue opens, Eltmo pages the schedule's alert channels and assigns it to whoever is on call. If nobody acknowledges it within the wait, it pages again and hands it to the next person. A schedule with no team or domain covers everything that no other schedule claims.</p>
      <ErrorBox error={err} />
      {canEdit && editing == null && <p><button className="primary" onClick={() => setEditing('new')}><Icon name="plus" size={14} /> New schedule</button></p>}
      {editing === 'new' && <ScheduleForm projectId={projectId} people={people} channels={alerts.data?.channels ?? []} onDone={() => { setEditing(null); reload() }} onCancel={() => setEditing(null)} />}
      <div className="table-wrap">
        <table>
          <thead><tr><th>Schedule</th><th>Covers</th><th>On call now</th><th>Next</th><th>Rotation</th><th>Escalates after</th><th>Pages</th>{canEdit && <th />}</tr></thead>
          <tbody>
            {schedules.map((s) => (
              <Fragment key={s.id}>
                <tr>
                  <td><b>{s.name}</b></td>
                  <td>{[...(s.match.teams ?? []).map((t) => `team ${t}`), ...(s.match.domains ?? []).map((d) => `domain ${d}`)].join(', ') || <span className="sub">Everything else</span>}</td>
                  <td>{s.on_call ?? <span className="sub">Nobody</span>}</td>
                  <td>{s.next ?? <span className="sub">–</span>}</td>
                  <td>{s.members.length} {s.members.length === 1 ? 'person' : 'people'}, every {s.rotation_days} {s.rotation_days === 1 ? 'day' : 'days'}</td>
                  <td>{s.escalate_minutes} min</td>
                  <td>{s.channel_ids.length ? s.channel_ids.map(chName).join(', ') : <span className="sub">Channels subscribed to incident events</span>}</td>
                  {canEdit && <td className="row" style={{ gap: 6 }}><button onClick={() => setEditing(s.id)}>Edit</button><button onClick={() => remove(s)}>Delete</button></td>}
                </tr>
                {editing === s.id && <tr><td colSpan={8}><ScheduleForm projectId={projectId} schedule={s} people={people} channels={alerts.data?.channels ?? []} onDone={() => { setEditing(null); reload() }} onCancel={() => setEditing(null)} /></td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
        {schedules.length === 0 && <Empty>{canEdit ? 'No on-call schedule yet. Without one, failing issues are only sent to channels subscribed to incident events, and nobody is assigned automatically.' : 'No on-call schedule yet. An admin can set one up.'}</Empty>}
      </div>
      <p className="sub">Subscribe a channel to <b>incident opened</b>, <b>escalated</b> and <b>resolved</b> on the <Link to={`/p/${projectId}/alerts`}>Alerts page</Link> to page a team without a schedule.</p>
    </>
  )
}

function ScheduleForm({ projectId, schedule, people, channels, onDone, onCancel }: {
  projectId: string; schedule?: Schedule; people: Person[]; channels: Channel[]; onDone: () => void; onCancel: () => void
}) {
  const [name, setName] = useState(schedule?.name ?? '')
  const [teams, setTeams] = useState((schedule?.match.teams ?? []).join(', '))
  const [domains, setDomains] = useState((schedule?.match.domains ?? []).join(', '))
  const [members, setMembers] = useState<string[]>(schedule?.members ?? [])
  const [days, setDays] = useState(String(schedule?.rotation_days ?? 7))
  const [start, setStart] = useState(schedule?.start_date?.slice(0, 10) ?? today())
  const [wait, setWait] = useState(String(schedule?.escalate_minutes ?? 60))
  const [chans, setChans] = useState<number[]>(schedule?.channel_ids ?? [])
  const [err, setErr] = useState<string | null>(null)
  const toggle = <T,>(list: T[], v: T) => (list.includes(v) ? list.filter((x) => x !== v) : [...list, v])
  const save = async () => {
    setErr(null)
    const body = { name, teams: csv(teams), domains: csv(domains), members, rotation_days: Number(days), start_date: start, escalate_minutes: Number(wait), channel_ids: chans }
    try {
      if (schedule) await api.put(`/api/projects/${projectId}/monitor/oncall/${schedule.id}`, body)
      else await api.post(`/api/projects/${projectId}/monitor/oncall`, body)
      onDone()
    } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel" style={{ margin: '10px 0' }}>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 1 }}><label>Name</label><input value={name} onChange={(e) => setName(e.target.value)} placeholder="Data engineering" /></div>
        <div className="field" style={{ flex: 1 }}><label>Teams it covers</label><input value={teams} onChange={(e) => setTeams(e.target.value)} placeholder="finance, growth (empty: everything else)" /></div>
        <div className="field" style={{ flex: 1 }}><label>Domains it covers</label><input value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="marketing" /></div>
      </div>
      <div className="field">
        <label>Rotation, in order (the first person is on call from the start date)</label>
        <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
          {people.map((p) => <label key={p.username} className="row" style={{ gap: 4 }}><input type="checkbox" checked={members.includes(p.username)} onChange={() => setMembers(toggle(members, p.username))} /> {p.name}</label>)}
          {people.length === 0 && <span className="sub">Nobody can work on this project yet.</span>}
        </div>
        {members.length > 0 && <div className="hint">Order: {members.join(' → ')}</div>}
      </div>
      <div className="row">
        <div className="field"><label>Each person for (days)</label><input type="number" min={1} max={90} value={days} onChange={(e) => setDays(e.target.value)} /></div>
        <div className="field"><label>Starting</label><input type="date" value={start} onChange={(e) => setStart(e.target.value)} /></div>
        <div className="field"><label>Escalate after (minutes)</label><input type="number" min={5} max={1440} value={wait} onChange={(e) => setWait(e.target.value)} /></div>
      </div>
      <div className="field">
        <label>Page these channels</label>
        <div className="row" style={{ gap: 12, flexWrap: 'wrap' }}>
          {channels.map((c) => <label key={c.id} className="row" style={{ gap: 4 }}><input type="checkbox" checked={chans.includes(c.id)} onChange={() => setChans(toggle(chans, c.id))} /> {c.name} <span className="sub">{c.kind}</span></label>)}
          {channels.length === 0 && <span className="sub">No alert channels yet. Add one on the Alerts page.</span>}
        </div>
      </div>
      <div className="row" style={{ gap: 8 }}>
        <button className="primary" onClick={save} disabled={!name.trim()}>Save schedule</button>
        <button onClick={onCancel}>Cancel</button>
      </div>
    </div>
  )
}
