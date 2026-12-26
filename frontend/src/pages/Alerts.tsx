import { Fragment, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api, type Environment, type Job } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Pending } from '../components/common'
import Combobox from '../components/Combobox'
import { opts, usePickLists } from '../components/pickLists'

type Kind = 'slack' | 'teams' | 'email' | 'pagerduty' | 'opsgenie' | 'webhook'
type SlaKind = 'model_freshness' | 'source_freshness' | 'job_finish'
interface Channel { id: number; name: string; kind: Kind; config: Record<string, string | string[]> }
type EventMap = Record<string, string>
interface Sla {
  id: number; kind: SlaKind; target: string; target_label: string; environment_id: number | null; environment: string | null
  max_age_minutes: number | null; deadline: string | null; timezone: string; channel_ids: number[]; enabled: boolean
  state: 'ok' | 'breached' | 'pending' | 'unknown'; detail: string | null; checked_at: string | null; changed_at: string | null
}
interface AlertEvent { id: number; at: string; kind: string; status: string; detail: string | null; channel: string | null; sla_id: number | null; job_run_id: number | null }
interface AlertsInfo { channels: Channel[]; slas: Sla[]; events: AlertEvent[]; event_types: EventMap; email_ready: boolean }

const KIND_LABEL: Record<Kind, string> = { slack: 'Slack', teams: 'Microsoft Teams', email: 'Email', pagerduty: 'PagerDuty', opsgenie: 'Opsgenie', webhook: 'Generic webhook' }
const SLA_LABEL: Record<SlaKind, string> = { model_freshness: 'Model freshness', source_freshness: 'Source freshness', job_finish: 'Job finishes by' }
const STATE: Record<string, string> = { ok: 'b-ok', breached: 'b-bad', pending: 'b-info', unknown: '' }
const MASK = '••••••••'
const TIMEZONES = (() => {
  try {
    return ['UTC', ...(Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf('timeZone').filter((z) => z !== 'UTC')]
  } catch {
    return ['UTC']
  }
})()
const mins = (n: number | null) => (n == null ? '' : n % 1440 === 0 ? `${n / 1440} d` : n % 60 === 0 ? `${n / 60} h` : `${n} min`)

function ChannelForm({ projectId, channel, emailReady, events, onDone }: { projectId: string; channel?: Channel; emailReady: boolean; events: EventMap; onDone: () => void }) {
  const [name, setName] = useState(channel?.name ?? '')
  const [kind, setKind] = useState<Kind>(channel?.kind ?? 'slack')
  const [cfg, setCfg] = useState<Record<string, string>>(() => {
    const c = channel?.config ?? {}
    return Object.fromEntries(Object.entries(c).filter(([k]) => k !== 'events').map(([k, v]) => [k, Array.isArray(v) ? v.join(', ') : String(v)]))
  })
  const [subs, setSubs] = useState<string[]>(() => ((channel?.config.events as string[] | undefined) ?? []))
  const [err, setErr] = useState<string | null>(null)
  const set = (k: string, v: string) => setCfg({ ...cfg, [k]: v })
  const save = async () => {
    setErr(null)
    try {
      const body = { name, kind, config: { ...cfg, events: subs } }
      if (channel) await api.put(`/api/alert-channels/${channel.id}`, body)
      else await api.post(`/api/projects/${projectId}/alert-channels`, body)
      onDone()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const secretHint = 'Or a vault reference such as ${vault:secret/data/pagerduty#key}'
  return (
    <div className="panel" style={{ marginTop: 10, background: 'var(--bg-2, transparent)' }}>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 1 }}><label>Name</label><input value={name} onChange={(e) => setName(e.target.value)} placeholder="Data on-call" /></div>
        <div className="field" style={{ flex: 1 }}>
          <label>Type</label>
          <select value={kind} onChange={(e) => { setKind(e.target.value as Kind); setCfg({}) }}>
            {(Object.keys(KIND_LABEL) as Kind[]).map((k) => <option key={k} value={k} disabled={k === 'email' && !emailReady}>{KIND_LABEL[k]}{k === 'email' && !emailReady ? ' (needs SMTP on the server)' : ''}</option>)}
          </select>
        </div>
      </div>
      {(kind === 'slack' || kind === 'teams') && (
        <div className="field">
          <label>{kind === 'slack' ? 'Incoming webhook URL' : 'Workflow webhook URL'}</label>
          <input value={cfg.webhook_url ?? ''} onFocus={() => cfg.webhook_url === MASK && set('webhook_url', '')} onChange={(e) => set('webhook_url', e.target.value)}
            placeholder={kind === 'slack' ? 'https://hooks.slack.com/services/…' : 'https://prod-00.westus.logic.azure.com/workflows/…'} />
          <div className="hint">
            {kind === 'slack' ? 'Create an incoming webhook for a channel in your Slack app settings.' : 'In Teams, add the Workflows template "Post to a channel when a webhook request is received" and paste its URL.'} {secretHint}
          </div>
        </div>
      )}
      {kind === 'pagerduty' && (
        <div className="row">
          <div className="field" style={{ flex: 2 }}>
            <label>Integration key</label>
            <input value={cfg.routing_key ?? ''} onFocus={() => cfg.routing_key === MASK && set('routing_key', '')} onChange={(e) => set('routing_key', e.target.value)} placeholder="Events API v2 routing key" />
            <div className="hint">From a PagerDuty service's Events API v2 integration. {secretHint}</div>
          </div>
          <div className="field" style={{ flex: 1 }}>
            <label>Severity</label>
            <select value={cfg.severity ?? 'critical'} onChange={(e) => set('severity', e.target.value)}>
              {['critical', 'error', 'warning', 'info'].map((s) => <option key={s}>{s}</option>)}
            </select>
          </div>
        </div>
      )}
      {kind === 'opsgenie' && (
        <div className="row">
          <div className="field" style={{ flex: 2 }}>
            <label>API key</label>
            <input value={cfg.api_key ?? ''} onFocus={() => cfg.api_key === MASK && set('api_key', '')} onChange={(e) => set('api_key', e.target.value)} placeholder="API integration key" />
            <div className="hint">{secretHint}</div>
          </div>
          <div className="field" style={{ flex: 1 }}><label>Region</label><select value={cfg.region ?? 'us'} onChange={(e) => set('region', e.target.value)}><option value="us">US</option><option value="eu">EU</option></select></div>
          <div className="field" style={{ flex: 1 }}><label>Priority</label><select value={cfg.priority ?? 'P2'} onChange={(e) => set('priority', e.target.value)}>{['P1', 'P2', 'P3', 'P4', 'P5'].map((p) => <option key={p}>{p}</option>)}</select></div>
        </div>
      )}
      {kind === 'email' && (
        <div className="field"><label>Send to</label><input value={cfg.to ?? ''} onChange={(e) => set('to', e.target.value)} placeholder="oncall@example.com, data-team@example.com" /></div>
      )}
      {kind === 'webhook' && (
        <div className="field"><label>Webhook URL</label><input value={cfg.url ?? ''} onChange={(e) => set('url', e.target.value)} placeholder="https://hooks.slack.com/services/…" /></div>
      )}
      {Object.keys(events).length ? (
        <div className="field">
          <label>Always send this channel</label>
          {Object.entries(events).map(([k, label]) => (
            <label key={k} style={{ display: 'block', fontWeight: 'normal' }}>
              <input type="checkbox" checked={subs.includes(k)} onChange={(e) => setSubs(e.target.checked ? [...subs, k] : subs.filter((x) => x !== k))} /> {label}
            </label>
          ))}
          <div className="hint">Applies to the whole project. Jobs, SLAs and contracts can still pick this channel on their own.</div>
        </div>
      ) : null}
      <div className="row"><button className="primary" onClick={save}>{channel ? 'Save channel' : 'Add channel'}</button><button className="ghost" onClick={onDone}>Cancel</button></div>
    </div>
  )
}

function SlaForm({ projectId, sla, channels, envs, jobs, onDone }: { projectId: string; sla?: Sla; channels: Channel[]; envs: Environment[]; jobs: Job[]; onDone: () => void }) {
  const prod = envs.find((e) => e.kind === 'production') ?? envs[0]
  const picks = usePickLists(projectId)
  const [f, setF] = useState({
    kind: sla?.kind ?? ('model_freshness' as SlaKind), target: sla?.target ?? '', environment_id: sla ? sla.environment_id : prod?.id ?? null,
    max_age_minutes: sla?.max_age_minutes ?? 1440, deadline: sla?.deadline ?? '07:00',
    timezone: sla?.timezone ?? (Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'), channel_ids: sla?.channel_ids ?? channels.map((c) => c.id), enabled: sla?.enabled ?? true,
  })
  const [err, setErr] = useState<string | null>(null)
  const set = <K extends keyof typeof f>(k: K, v: (typeof f)[K]) => setF({ ...f, [k]: v })
  const save = async () => {
    setErr(null)
    try {
      if (sla) await api.put(`/api/slas/${sla.id}`, f)
      else await api.post(`/api/projects/${projectId}/slas`, f)
      onDone()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const projectJobs = jobs.filter((j) => String(j.project_id) === projectId)
  return (
    <div className="panel" style={{ marginTop: 10 }}>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 1 }}>
          <label>Watch</label>
          <select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value as SlaKind, target: '' })}>
            {(Object.keys(SLA_LABEL) as SlaKind[]).map((k) => <option key={k} value={k}>{SLA_LABEL[k]}</option>)}
          </select>
        </div>
        {f.kind !== 'job_finish' && (
          <div className="field" style={{ flex: 1 }}>
            <label>Environment</label>
            <select value={f.environment_id ?? ''} onChange={(e) => set('environment_id', e.target.value ? Number(e.target.value) : null)}>
              <option value="">Main checkout</option>
              {envs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
            </select>
          </div>
        )}
        <div className="field" style={{ flex: 2 }}>
          <label>{f.kind === 'job_finish' ? 'Job' : f.kind === 'model_freshness' ? 'Model' : 'Source'}</label>
          {f.kind === 'job_finish' ? (
            <Combobox ariaLabel="Job" value={String(f.target ?? '')} onChange={(v) => set('target', v)} placeholder="Pick a job"
              options={projectJobs.map((j) => ({ value: String(j.id), label: j.name }))} />
          ) : (
            <Combobox ariaLabel={f.kind === 'model_freshness' ? 'Model' : 'Source'} value={f.target} onChange={(v) => set('target', v)}
              placeholder={f.kind === 'model_freshness' ? 'Pick a model' : 'Pick a source'} emptyText="Nothing found. Build the project first."
              options={opts([...new Set([...(f.kind === 'model_freshness' ? picks?.models ?? [] : picks?.sources ?? []), ...(f.target ? [f.target] : [])])])} />
          )}
        </div>
      </div>
      {f.kind === 'job_finish' ? (
        <div className="row">
          <div className="field" style={{ flex: 1 }}><label>Must succeed by</label><input type="time" value={f.deadline} onChange={(e) => set('deadline', e.target.value)} /></div>
          <div className="field" style={{ flex: 2 }}><label>Time zone</label><select value={f.timezone} onChange={(e) => set('timezone', e.target.value)}>{TIMEZONES.map((z) => <option key={z}>{z}</option>)}</select></div>
        </div>
      ) : (
        <div className="field">
          <label>{f.kind === 'model_freshness' ? 'Built successfully within (minutes)' : 'Newest row no older than (minutes)'}</label>
          <input type="number" min={5} value={f.max_age_minutes} onChange={(e) => set('max_age_minutes', Number(e.target.value))} />
          <div className="hint">{mins(f.max_age_minutes)}{f.kind === 'source_freshness' && ' · read from the environment\'s latest dbt source freshness step'}</div>
        </div>
      )}
      <div className="field">
        <label>Page</label>
        {channels.length ? channels.map((c) => (
          <label key={c.id} className="row chk" style={{ marginRight: 12, display: 'inline-flex' }}>
            <input type="checkbox" checked={f.channel_ids.includes(c.id)} onChange={(e) => set('channel_ids', e.target.checked ? [...f.channel_ids, c.id] : f.channel_ids.filter((x) => x !== c.id))} /> {c.name}
          </label>
        )) : <span className="hint">Add a channel first; until then breaches only show here.</span>}
      </div>
      <div className="row"><button className="primary" onClick={save}>{sla ? 'Save SLA' : 'Add SLA'}</button><button className="ghost" onClick={onDone}>Cancel</button></div>
    </div>
  )
}

export default function Alerts() {
  const { projectId } = useParams()
  const { canProject } = useSession()
  const admin = canProject('admin')
  const { data, error, reload } = useApi<AlertsInfo>(`/api/projects/${projectId}/alerts`)
  const { data: envs } = useApi<Environment[]>(`/api/projects/${projectId}/environments`)
  const { data: jobs } = useApi<Job[]>(admin ? '/api/jobs' : null)  // only the SLA form needs jobs
  const [editing, setEditing] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [tested, setTested] = useState<Record<number, string>>({})
  if (!data) return <Pending error={error} />
  const deployEnvs = (envs ?? []).filter((e) => e.kind !== 'development')
  const done = () => { setEditing(null); reload() }
  const act = async (fn: () => Promise<unknown>) => {
    setErr(null)
    try {
      await fn()
      reload()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const chName = (id: number) => data.channels.find((c) => c.id === id)?.name
  const breached = data.slas.filter((s) => s.state === 'breached').length

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Alerts and SLAs</h1>
          <div className="sub">Page the on-call person when data is late or a job fails, and close the page when it recovers.</div>
        </div>
      </div>
      <ErrorBox error={err} />

      <div className="grid g3" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{breached ? <span style={{ color: 'var(--bad)' }}>{breached} breached</span> : 'All met'}</div><div className="l">{data.slas.length} SLA{data.slas.length === 1 ? '' : 's'}</div></div>
        <div className="panel stat"><div className="v">{data.channels.length}</div><div className="l">alert channel{data.channels.length === 1 ? '' : 's'}</div></div>
        <div className="panel stat"><div className="v">{data.events.filter((e) => e.kind === 'trigger').length}</div><div className="l">page{data.events.filter((e) => e.kind === 'trigger').length === 1 ? '' : 's'} sent recently</div></div>
      </div>

      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="spread">
          <div>
            <h2>SLAs</h2>
            <div className="hint">Checked every minute. A breach pages the SLA's channels once; recovery resolves the page.</div>
          </div>
          {admin && editing !== 'sla:new' && <button className="primary" onClick={() => setEditing('sla:new')}>Add SLA</button>}
        </div>
        {editing === 'sla:new' && <SlaForm projectId={projectId!} channels={data.channels} envs={deployEnvs} jobs={jobs ?? []} onDone={done} />}
        {!data.slas.length && editing !== 'sla:new' ? (
          <div className="hint" style={{ marginTop: 8 }}>No SLAs yet. For example: the <span className="mono">customers</span> model must have built in Production within the last 24 hours.</div>
        ) : (
          <table style={{ marginTop: 8 }}>
            <thead><tr><th>State</th><th>What</th><th>Limit</th><th>Pages</th><th>Last check</th><th /></tr></thead>
            <tbody>
              {data.slas.map((s) => (
                <Fragment key={s.id}>
                  <tr style={{ opacity: s.enabled ? 1 : 0.55 }}>
                    <td><span className={'badge ' + (STATE[s.state] ?? '')}>{s.state === 'unknown' ? 'not checked' : s.state}</span></td>
                    <td>
                      <b>{SLA_LABEL[s.kind]}</b> <span className="mono">{s.target_label}</span>{s.environment && <span className="badge" style={{ marginLeft: 6 }}>{s.environment}</span>}
                      <div className="hint">{s.detail}</div>
                    </td>
                    <td>{s.kind === 'job_finish' ? `by ${s.deadline} ${s.timezone}` : `within ${mins(s.max_age_minutes)}`}</td>
                    <td>{s.channel_ids.map(chName).filter(Boolean).join(', ') || <span className="hint">nobody</span>}</td>
                    <td>{fmtTime(s.checked_at)}</td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <button className="ghost" onClick={() => act(() => api.post(`/api/slas/${s.id}/check`))}>Check now</button>
                      {admin && <button className="ghost" onClick={() => setEditing(`sla:${s.id}`)}>Edit</button>}
                      {admin && <button className="ghost" onClick={() => window.confirm('Delete this SLA? It stops being checked and its alert history is kept.') && act(() => api.del(`/api/slas/${s.id}`))}>Delete</button>}
                    </td>
                  </tr>
                  {editing === `sla:${s.id}` && <tr><td colSpan={6}><SlaForm projectId={projectId!} sla={s} channels={data.channels} envs={deployEnvs} jobs={jobs ?? []} onDone={done} /></td></tr>}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="spread">
          <div>
            <h2>Alert channels</h2>
            <div className="hint">Where pages go. Pick channels on an SLA, or on a job under "If something goes wrong" to page when it fails.</div>
          </div>
          {admin && editing !== 'ch:new' && <button className="primary" onClick={() => setEditing('ch:new')}>Add channel</button>}
        </div>
        {editing === 'ch:new' && <ChannelForm projectId={projectId!} emailReady={data.email_ready} events={data.event_types} onDone={done} />}
        {!data.channels.length && editing !== 'ch:new' ? <div className="hint" style={{ marginTop: 8 }}>No channels yet.</div> : (
          <table style={{ marginTop: 8 }}>
            <thead><tr><th>Channel</th><th>Type</th><th>Sends to</th><th /></tr></thead>
            <tbody>
              {data.channels.map((c) => (
                <Fragment key={c.id}>
                  <tr>
                    <td><b>{c.name}</b>{tested[c.id] && <div className="hint">{tested[c.id]}</div>}</td>
                    <td>{KIND_LABEL[c.kind]}</td>
                    <td className="mono" style={{ fontSize: 12 }}>
                      {c.kind === 'email' ? (c.config.to as string[]).join(', ') : c.kind === 'webhook' ? String(c.config.url).replace(/^(https:\/\/[^/]+).*/, '$1/…') : c.kind === 'slack' || c.kind === 'teams' ? 'Webhook'
                        : c.kind === 'opsgenie' ? `${String(c.config.region ?? 'us').toUpperCase()} · ${c.config.priority ?? 'P2'}` : `severity ${c.config.severity ?? 'critical'}`}
                    </td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      {admin && <button className="ghost" onClick={async () => {
                        setTested({ ...tested, [c.id]: 'Sending a test alert…' })
                        const r = await api.post<{ ok: boolean; error?: string }>(`/api/alert-channels/${c.id}/test`).catch((e) => ({ ok: false, error: (e as Error).message }))
                        setTested({ ...tested, [c.id]: r.ok ? 'Test alert sent (and resolved)' : `Test failed: ${r.error}` })
                        reload()
                      }}>Send test</button>}
                      {admin && <button className="ghost" onClick={() => setEditing(`ch:${c.id}`)}>Edit</button>}
                      {admin && <button className="ghost" onClick={() => window.confirm(`Delete the channel ${c.name}? Alerts and contracts that used it stop notifying it.`) && act(() => api.del(`/api/alert-channels/${c.id}`))}>Delete</button>}
                    </td>
                  </tr>
                  {editing === `ch:${c.id}` && <tr><td colSpan={4}><ChannelForm projectId={projectId!} channel={c} emailReady={data.email_ready} events={data.event_types} onDone={done} /></td></tr>}
                </Fragment>
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="panel">
        <h2>Recent alerts</h2>
        {!data.events.length ? <Empty>No alerts sent yet.</Empty> : (
          <table>
            <thead><tr><th>When</th><th>Action</th><th>Channel</th><th>What</th></tr></thead>
            <tbody>
              {data.events.map((e) => (
                <tr key={e.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{fmtTime(e.at)}</td>
                  <td>
                    <span className={'badge ' + (e.status === 'failed' ? 'b-bad' : e.kind === 'trigger' ? 'b-warn' : e.kind === 'resolve' ? 'b-ok' : '')}>
                      {e.status === 'failed' ? `${e.kind} failed` : e.kind === 'trigger' ? 'paged' : e.kind === 'resolve' ? 'resolved' : e.kind}
                    </span>
                  </td>
                  <td>{e.channel ?? '–'}</td>
                  <td>{e.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </>
  )
}
