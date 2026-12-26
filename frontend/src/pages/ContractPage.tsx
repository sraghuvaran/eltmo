import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, qs } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Pending } from '../components/common'
import { EditNotice, useFileEditing } from '../components/editing'
import { CheckStatus, ContractStatus, DiffBox, DirectionBadge, Problems, type Diff, type Problem } from './Contracts'
import { ActionBar } from '../components/ui'
import ContractForm, { type Form } from '../components/ContractForm'
import Combobox from '../components/Combobox'
import { opts, usePickLists } from '../components/pickLists'

interface Check { id: string; kind: string; title: string; status: 'passed' | 'failed' | 'warning' | 'skipped' | 'info'; detail: string; column: string | null; severity: string }
interface Consumer {
  id: number; consumer: string; team: string | null; contact: string | null; kind: string; uses: string[]
  version_pin: string | null; acknowledged_version: string | null; note: string | null; needs_ack: boolean; created_by: string | null; updated_at: string
}
interface Detail {
  form: Form
  doc?: { schema?: { properties?: { name: string }[] }[] }
  name: string; file: string; yaml: string; error?: string; version: string; status: string; direction: 'inbound' | 'outbound'
  target: string | null; owner: string | null; team: string | null; problems: Problem[]; cli: boolean; environment: string
  check: { status: string; checked_at: string; summary: { total: number; passed: number; failed: number; warning: number; skipped: number; info: number }; results: Check[]; trigger_name: string | null } | null
  history: { id: number; status: string; checked_at: string; version: string; failed: number }[]
  consumers: Consumer[]; detected_consumers: { unique_id: string; name: string; type: string; owner: string | null; team: string | null }[]
  versions: { id: number; version: string; change_summary: string | null; saved_by: string | null; saved_at: string }[]
}

const ICON: Record<string, string> = { passed: '✓', failed: '✕', warning: '!', skipped: '–', info: 'i' }
const COLOR: Record<string, string> = { passed: '#146b3e', failed: '#b03c0b', warning: '#855400', skipped: '#5f6c66', info: '#5a3ea6' }
const KINDS: Record<string, string> = { schema: 'Schema', quality: 'Quality rules', tests: 'dbt, Elementary and expectation tests', sla: 'Service levels', lint: 'Hygiene' }
const HIST: Record<string, string> = { healthy: '#146b3e', warning: '#d99a1c', breached: '#b03c0b', unknown: '#a9b8af' }

function Checks({ check }: { check: NonNullable<Detail['check']> }) {
  const groups = Object.keys(KINDS).map((k) => [k, check.results.filter((r) => r.kind === k)] as const).filter(([, rs]) => rs.length)
  return (
    <div className="stack">
      {groups.map(([kind, rs]) => (
        <div key={kind}>
          <h3 style={{ margin: '8px 0 4px' }}>{KINDS[kind]}</h3>
          <div className="table-wrap">
            <table>
              <tbody>
                {rs.map((r) => (
                  <tr key={r.id}>
                    <td style={{ width: 28, color: COLOR[r.status], fontWeight: 700, textAlign: 'center' }} title={r.status}>{ICON[r.status]}</td>
                    <td style={{ width: '28%' }}>{r.column ? <span className="mono">{r.title}</span> : r.title}{r.severity === 'warning' && r.status !== 'passed' && <span className="sub"> (warning level)</span>}</td>
                    <td className="sub" style={{ fontSize: 13 }}>{r.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
    </div>
  )
}

function ConsumerForm({ projectId, name, columns, onDone, initial }: { projectId: string; name: string; columns: string[]; onDone: () => void; initial?: { consumer: string; kind: string; id?: number; contact?: string | null; uses?: string[]; version_pin?: string | null } }) {
  const [consumer, setConsumer] = useState(initial?.consumer ?? '')
  const [kind, setKind] = useState(initial?.kind ?? 'team')
  const [contact, setContact] = useState(initial?.contact ?? '')
  const [uses, setUses] = useState((initial?.uses ?? []).join(', '))
  const [pin, setPin] = useState(initial?.version_pin ?? '')
  const [err, setErr] = useState<string | null>(null)
  const picks = usePickLists(projectId)
  const whoOptions = [...opts(picks?.teams, 'team'), ...opts(picks?.models, 'model'), ...(picks?.people ?? [])]
  const usesList = uses.split(',').map((s) => s.trim()).filter(Boolean)
  const save = async () => {
    setErr(null)
    try {
      const body = { consumer, kind, contact, uses: uses.split(',').map((s) => s.trim()).filter(Boolean), version_pin: pin }
      if (initial?.id) await api.put(`/api/projects/${projectId}/contract-consumers/${initial.id}`, body)
      else await api.post(`/api/projects/${projectId}/contracts/${encodeURIComponent(name)}/consumers`, body)
      onDone()
    } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel" style={{ marginTop: 10 }}>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 2 }}><label>Who (team, dashboard or pipeline)</label><Combobox freeText whole ariaLabel="Who" value={consumer} onChange={setConsumer} options={whoOptions} placeholder="Pick a team or model, or type a name" /></div>
        <div className="field"><label>Kind</label>
          <select value={kind} onChange={(e) => setKind(e.target.value)}>{['team', 'model', 'dashboard', 'pipeline', 'application', 'other'].map((k) => <option key={k}>{k}</option>)}</select>
        </div>
        <div className="field" style={{ flex: 2 }}><label>Contact</label><input value={contact} onChange={(e) => setContact(e.target.value)} placeholder="bi@example.com" /></div>
      </div>
      <div className="row">
        <div className="field" style={{ flex: 3 }}><label>Columns you use (optional)</label><Combobox multiple ariaLabel="Columns you use" value={usesList} onChange={(v) => setUses(v.join(', '))} options={opts([...new Set([...columns, ...usesList])])} placeholder="Pick columns" /></div>
        <div className="field"><label>Version you rely on</label><input value={pin} onChange={(e) => setPin(e.target.value)} placeholder="1.x" /></div>
        <button className="primary" onClick={save} disabled={!consumer.trim()} style={{ alignSelf: 'end' }}>{initial?.id ? 'Save' : 'Sign up'}</button>
      </div>
    </div>
  )
}

function Consumers({ projectId, d, reload }: { projectId: string; d: Detail; reload: () => void }) {
  const { can, user } = useSession()
  const mine = (c: Consumer) => can('steward') || (!!user && c.created_by === user.username) // who signed it up, or a data steward
  const [adding, setAdding] = useState<{ consumer: string; kind: string; id?: number; contact?: string | null; uses?: string[]; version_pin?: string | null } | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const columns = (d.doc?.schema?.[0]?.properties ?? []).map((p) => p.name)
  const act = async (fn: () => Promise<unknown>) => { setErr(null); try { await fn(); reload() } catch (e) { setErr((e as Error).message) } }
  return (
    <div className="panel">
      <div className="spread">
        <h2>Consumers ({d.consumers.length})</h2>
        <button onClick={() => setAdding(adding ? null : { consumer: '', kind: 'team' })}>Sign up as a consumer</button>
      </div>
      <p className="hint">Consumers are emailed when this contract is breached or a new version is published (give an email address as contact), and must acknowledge a new major version. Pull requests that break it list them.</p>
      <ErrorBox error={err} />
      {adding && <ConsumerForm key={`${adding.id ?? 'new'}:${adding.consumer}`} projectId={projectId} name={d.name} columns={columns} initial={adding} onDone={() => { setAdding(null); reload() }} />}
      {d.consumers.length > 0 && (
        <div className="table-wrap" style={{ marginTop: 10 }}>
          <table>
            <thead><tr><th>Consumer</th><th>Contact</th><th>Uses</th><th>Acknowledged</th><th /></tr></thead>
            <tbody>
              {d.consumers.map((c) => (
                <tr key={c.id}>
                  <td><b>{c.consumer}</b> <span className="badge">{c.kind}</span></td>
                  <td>{c.contact ?? <span className="sub">–</span>}</td>
                  <td className="sub">{c.uses.join(', ') || 'all'}{c.version_pin ? ` · relies on ${c.version_pin}` : ''}</td>
                  <td>{c.needs_ack ? <span className="badge b-warn">v{c.acknowledged_version ?? '?'}, now v{d.version}</span> : <span className="badge b-ok">v{c.acknowledged_version}</span>}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    {c.needs_ack && <button onClick={() => act(() => api.post(`/api/projects/${projectId}/contract-consumers/${c.id}/acknowledge`))}>Acknowledge v{d.version}</button>}
                    {mine(c) && <button className="ghost" onClick={() => setAdding({ id: c.id, consumer: c.consumer, kind: c.kind, contact: c.contact, uses: c.uses, version_pin: c.version_pin })}>Edit</button>}
                    {mine(c) && <button className="ghost danger" onClick={() => window.confirm(`Remove ${c.consumer} as a consumer of ${d.name}? They stop being told about changes.`) && act(() => api.del(`/api/projects/${projectId}/contract-consumers/${c.id}`))}>Remove</button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {d.detected_consumers.length > 0 && (
        <div style={{ marginTop: 12 }}>
          <div className="sub" style={{ marginBottom: 6 }}>Read in this dbt project, not signed up yet:</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {d.detected_consumers.map((x) => (
              <button key={x.unique_id} className="icon" onClick={() => setAdding({ consumer: x.name, kind: x.type === 'exposure' || x.type === 'report' ? 'dashboard' : x.type === 'model' ? 'model' : 'other' })} title={x.owner ? `owner ${x.owner}` : undefined}>+ {x.name} <span className="sub">({x.type})</span></button>
            ))}
          </div>
        </div>
      )}
      {!d.consumers.length && !d.detected_consumers.length && !adding && <Empty>Nobody has signed up yet.</Empty>}
    </div>
  )
}

/** Which consumers got the email about a new version, and who did not and why. */
function saidTo(people?: { consumer: string; told: boolean; reason?: string }[]) {
  const yes = (people ?? []).filter((p) => p.told).map((p) => p.consumer)
  const no = (people ?? []).filter((p) => !p.told).map((p) => `${p.consumer} (${p.reason})`)
  return (yes.length ? ` Emailed ${yes.join(', ')}.` : '') + (no.length ? ` Not reached: ${no.join(', ')}.` : '')
}

/** What a save said. The page holds it, because the editor starts afresh when the saved file comes back. */
interface Saved { note: string; diff: Diff | null; raw: boolean }

function Editor({ projectId, d, reload, saved, setSaved }: { projectId: string; d: Detail; reload: () => void; saved: Saved | null; setSaved: (s: Saved | null) => void }) {
  const { can } = useSession()
  const { canEdit, reason } = useFileEditing()
  const [text, setText] = useState(d.yaml)
  const [raw, setRaw] = useState(saved?.raw ?? false)
  const [busy, setBusy] = useState(false)
  const [problems, setProblems] = useState<Problem[]>([])
  const [diff, setDiff] = useState<Diff | null>(saved?.diff ?? null)
  const [err, setErr] = useState<string | null>(null)
  const [force, setForce] = useState(false)
  const [out, setOut] = useState<string | null>(null)
  const base = `/api/projects/${projectId}/contracts`
  const validate = async () => {
    setErr(null)
    const r = await api.post<{ problems: Problem[]; diff: Diff | null }>(`${base}/validate`, { yaml: text })
    setProblems(r.problems); setDiff(r.diff)
  }
  const save = async () => {
    setErr(null); setSaved(null)
    try {
      const r = await api.put<{ diff: Diff | null; notified: number; consumers_told?: { consumer: string; told: boolean; reason?: string }[] }>(`${base}/${encodeURIComponent(d.name)}`, { yaml: text, force })
      setSaved({ note: `Saved to ${d.file}. Commit it from the Git page.${r.notified ? ` ${r.notified} channel(s) told about the change.` : ''}${saidTo(r.consumers_told)}`, diff: r.diff, raw })
      setDiff(r.diff); setForce(false); reload()
    } catch (e) { setErr((e as Error).message) }
  }
  const cli = async (what: 'lint' | string) => {
    setErr(null); setOut(null)
    try {
      const r = what === 'lint' ? await api.post<{ output: string }>(`${base}/${encodeURIComponent(d.name)}/lint`) : await api.get<{ content: string }>(`${base}/${encodeURIComponent(d.name)}/export${qs({ format: what })}`)
      setOut('output' in r ? r.output : r.content)
    } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel">
      <div className="spread">
        <h2>Terms <span className="sub mono" style={{ fontSize: 12 }}>{d.file}</span></h2>
        {d.cli && (
          <span className="row">
            <button onClick={() => cli('lint')}>Lint (datacontract)</button>
            <select value="" onChange={(e) => e.target.value && cli(e.target.value)}>
              <option value="">Export as…</option>
              {['jsonschema', 'sql', 'dbt', 'dbt-sources', 'avro', 'html', 'markdown', 'great-expectations', 'soda'].map((f) => <option key={f}>{f}</option>)}
            </select>
          </span>
        )}
      </div>
      <EditNotice reason={reason} />
      <ErrorBox error={err} />
      {saved && <div className="notice" role="status" style={{ marginBottom: 12 }} onClick={() => setSaved(null)}>{saved.note}</div>}
      <div className="seg" role="group" aria-label="Edit as" style={{ marginBottom: 12 }}>
        <button className={raw ? '' : 'on'} aria-pressed={!raw} onClick={() => setRaw(false)}>Form</button>
        <button className={raw ? 'on' : ''} aria-pressed={raw} disabled={busy} onClick={() => setRaw(true)}>YAML</button>
      </div>
      {raw ? <textarea aria-label="Contract YAML" className="mono" rows={26} style={{ width: '100%' }} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} readOnly={!canEdit} />
        : <ContractForm projectId={projectId} yaml={text} onYaml={setText} onBusy={setBusy} disabled={!canEdit} initial={{ yaml: d.yaml, form: d.form }} />}
      <Problems problems={problems} />
      <DiffBox diff={diff} />
      {out && <pre className="mono" style={{ maxHeight: 300, overflow: 'auto', background: 'var(--bg)', padding: 10, border: '1px solid var(--line)', borderRadius: 8 }}>{out}</pre>}
      {canEdit && (
        <div className="row" style={{ justifyContent: 'flex-end' }}>
          {err?.includes('major version') && !can('admin') && <span className="sub">A project admin can save this without the new major version.</span>}
          {err?.includes('major version') && can('admin') && <label className="row" style={{ gap: 6 }}><input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />Save anyway (admins: breaks consumers)</label>}
          <button onClick={validate} disabled={busy}>Validate and compare</button>
          <button className="primary" onClick={save} disabled={busy || text === d.yaml}>Save</button>
          {text !== d.yaml && <button className="ghost" onClick={() => { setText(d.yaml); setProblems([]); setDiff(null); setErr(null) }}>Discard changes</button>}
        </div>
      )}
    </div>
  )
}

export default function ContractPage() {
  const { projectId = '', name = '' } = useParams()
  const navigate = useNavigate()
  const { can } = useSession()
  const { canEdit, reason } = useFileEditing()
  const [params, setParams] = useSearchParams()
  const { data: d, error, reload } = useApi<Detail>(`/api/projects/${projectId}/contracts/${encodeURIComponent(name)}`)
  type Tab = 'checks' | 'consumers' | 'versions' | 'file'
  const q = params.get('tab')
  const tab: Tab = q === 'file' || q === 'consumers' || q === 'versions' ? q : 'checks'
  const [saved, setSaved] = useState<Saved | null>(null)
  const setTab = (t: Tab) => { setSaved(null); setParams(t === 'checks' ? {} : { tab: t }, { replace: true }) }
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const run = async () => {
    setBusy(true); setErr(null)
    try { await api.post(`/api/projects/${projectId}/contracts/${encodeURIComponent(name)}/check`); reload() } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const remove = async () => {
    if (!window.confirm(`Delete the contract ${name}${d?.consumers.length ? ` (${d.consumers.length} consumers will lose their sign-ups)` : ''}? Its file is removed from your workspace; commit the deletion from the Git page. Its saved version history in Eltmo is removed too.`)) return
    try { await api.del(`/api/projects/${projectId}/contracts/${encodeURIComponent(name)}`); navigate(`/p/${projectId}/contracts`) } catch (e) { setErr((e as Error).message) }
  }
  if (error) return <><p><Link to={`/p/${projectId}/contracts`}>← Contracts</Link></p><ErrorBox error={error} /></>
  if (!d) return <Pending error={error} />
  if (d.error) return <><p><Link to={`/p/${projectId}/contracts`}>← Contracts</Link></p><ErrorBox error={`${d.file}: ${d.error}`} /><pre className="mono">{d.yaml}</pre></>
  const chk = d.check
  const awaiting = d.consumers.filter((c) => c.needs_ack).length
  return (
    <>
      <p style={{ margin: 0 }}><Link to={`/p/${projectId}/contracts`}>← Contracts</Link></p>
      <div className="page-head">
        <div>
          <h1>{d.name} <span className="sub" style={{ fontSize: 16 }}>v{d.version}</span></h1>
          <div className="row" style={{ gap: 6 }}>
            <DirectionBadge value={d.direction} /><ContractStatus value={d.status} /><CheckStatus value={chk?.status} />
            {d.owner && <span className="sub">owner {d.owner}</span>}
            {d.target && !d.target.startsWith('dlt:') && <Link to={`/p/${projectId}/catalog/${encodeURIComponent(d.target)}`}>open {d.target.split('.').pop()} in the catalog</Link>}
          </div>
        </div>
        <ActionBar>
          {can('developer') && <button className="primary" onClick={run} disabled={busy}>{busy ? 'Checking…' : 'Check now'}</button>}
          {canEdit && <button onClick={() => setTab('file')}>Edit</button>}
          {canEdit && <button className="ghost danger" onClick={remove}>Delete</button>}
        </ActionBar>
      </div>
      <EditNotice reason={reason} />
      <ErrorBox error={err} />
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{chk ? `${chk.summary.passed}/${chk.summary.passed + chk.summary.failed + chk.summary.warning}` : '–'}</div><div className="l">Checks passing ({d.environment})</div></div>
        <div className="panel stat"><div className="v">{chk?.summary.failed ?? '–'}</div><div className="l">Failed</div></div>
        <div className="panel stat"><div className="v">{d.consumers.length}</div><div className="l">Consumers{awaiting ? `, ${awaiting} to acknowledge` : ''}</div></div>
        <div className="panel stat"><div className="v" style={{ fontSize: 15 }}>{chk ? fmtTime(chk.checked_at) : 'never'}</div><div className="l">Last checked{chk?.trigger_name ? ` (${chk.trigger_name})` : ''}</div></div>
      </div>
      {d.history.length > 1 && (
        <div style={{ display: 'flex', gap: 3, marginBottom: 12, alignItems: 'center' }} aria-label="Check history">
          <span className="sub" style={{ marginRight: 6 }}>History</span>
          {[...d.history].reverse().map((h) => <span key={h.id} title={`${h.status} · ${fmtTime(h.checked_at)} · v${h.version}`} style={{ width: 10, height: 18, borderRadius: 2, background: HIST[h.status] ?? '#a9b8af' }} />)}
        </div>
      )}
      <Problems problems={d.problems} />
      <div className="tabs">
        <button className={tab === 'checks' ? 'on' : ''} onClick={() => setTab('checks')}>Checks</button>
        <button className={tab === 'consumers' ? 'on' : ''} onClick={() => setTab('consumers')}>Consumers ({d.consumers.length})</button>
        <button className={tab === 'versions' ? 'on' : ''} onClick={() => setTab('versions')}>Versions ({d.versions.length})</button>
        <button className={tab === 'file' ? 'on' : ''} onClick={() => setTab('file')}>Terms of the contract</button>
      </div>
      {tab === 'checks' && (chk ? <Checks check={chk} /> : <Empty>Not checked yet. {can('developer') ? 'Press Check now.' : ''}</Empty>)}
      {tab === 'consumers' && <Consumers projectId={projectId} d={d} reload={reload} />}
      {tab === 'versions' && (
        <div className="panel">
          <h2>Versions saved in Eltmo</h2>
          <p className="hint">Every save is kept here. Git holds the same history once you commit the file. A breaking change needs a new major version.</p>
          <div className="table-wrap"><table><tbody>
            {d.versions.map((v) => (
              <tr key={v.id}><td><b>v{v.version}</b></td><td className="sub">{v.change_summary ?? ''}</td><td className="sub">{v.saved_by ?? ''} {fmtTime(v.saved_at)}</td></tr>
            ))}
          </tbody></table></div>
        </div>
      )}
      {tab === 'file' && <Editor key={d.yaml} projectId={projectId} d={d} reload={reload} saved={saved} setSaved={setSaved} />}
    </>
  )
}
