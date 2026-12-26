import Icon from '../components/Icon'
import ContractForm from '../components/ContractForm'
import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import { EditNotice, useFileEditing } from '../components/editing'
import { ActionBar } from '../components/ui'

export interface CheckSummary { total: number; passed: number; failed: number; warning: number; skipped: number; info: number }
export interface ContractRow {
  name: string; file: string; error?: string; version: string; status: string; direction: 'inbound' | 'outbound'
  target: string | null; owner: string | null; team: string | null; domain: string | null; purpose: string | null
  tables: string[]; columns: number; freshness: string | null; errors: number; warnings: number
  check: { status: string; checked_at: string; summary: CheckSummary; version: string } | null
  consumers: number; awaiting_ack: number
}
interface Coverage {
  models: { unique_id: string; name: string; why: string; readers: number; owner: string | null }[]
  sources: { unique_id: string; name: string; readers: number; freshness: boolean }[]
  pipelines: { name: string; target: string }[]
}
interface ContractSettings { enabled: boolean; every_minutes: number; environment_id: number | null; channel_ids: number[]; notify_consumers: boolean; block_ci: boolean }
interface Overview {
  environment: string; contracts: ContractRow[]; coverage: Coverage; settings: ContractSettings; cli: boolean
  counts: { contracts: number; breached: number; warning: number; healthy: number; unknown: number; awaiting_ack: number; invalid: number }
  channels: { id: number; name: string; kind: string }[]; environments: { id: number; name: string }[]
}
export interface Problem { level: 'error' | 'warning'; path: string; text: string }
export interface Diff { breaking: string[]; additive: string[]; changes: string[]; required_bump: string; version_ok: boolean; old_version?: string; new_version?: string; needed_version: string }

const STATUS_CLASS: Record<string, string> = { active: 'b-ok', draft: '', proposed: 'b-info', deprecated: 'b-warn', retired: 'b-bad' }
const CHECK_CLASS: Record<string, string> = { healthy: 'b-ok', warning: 'b-warn', breached: 'b-bad', unknown: '' }
const CHECK_TEXT: Record<string, string> = { healthy: 'keeping its promise', warning: 'warnings', breached: 'breached', unknown: 'not checked' }

export const ContractStatus = ({ value }: { value: string }) => <span className={`badge ${STATUS_CLASS[value] ?? ''}`}>{value}</span>
export const CheckStatus = ({ value }: { value?: string | null }) => <span className={`badge ${CHECK_CLASS[value ?? 'unknown'] ?? ''}`}>{CHECK_TEXT[value ?? 'unknown'] ?? value}</span>
export const DirectionBadge = ({ value }: { value: string }) => (
  <span className="badge b-info" title={value === 'inbound' ? 'An agreement about data we receive' : 'A promise about data we publish'}>{value === 'inbound' ? '↓ inbound' : '↑ outbound'}</span>
)

export function Problems({ problems }: { problems: Problem[] }) {
  if (!problems.length) return null
  return (
    <ul className="stack" style={{ margin: '8px 0', paddingLeft: 18 }}>
      {problems.map((p, i) => (
        <li key={i} style={{ color: p.level === 'error' ? 'var(--bad)' : undefined }}>
          <b>{p.level === 'error' ? 'Fix' : 'Consider'}</b> {p.path && <span className="mono">{p.path}</span>} {p.text}
        </li>
      ))}
    </ul>
  )
}

export function DiffBox({ diff }: { diff: Diff | null }) {
  if (!diff || diff.required_bump === 'none') return null
  return (
    <div className="notice" style={{ margin: '8px 0' }}>
      <b>{diff.breaking.length ? 'Breaking change' : diff.additive.length ? 'Compatible change' : 'Small change'}</b>
      {' '}from {diff.old_version} to {diff.new_version}. {diff.version_ok ? 'The version number matches.' : `The version should be at least ${diff.needed_version}.`}
      {[...diff.breaking.map((t) => ['b-bad', t]), ...diff.additive.map((t) => ['b-ok', t]), ...diff.changes.map((t) => ['', t])].slice(0, 12).map(([c, t], i) => (
        <div key={i}><span className={`badge ${c}`}>{c === 'b-bad' ? 'breaking' : c === 'b-ok' ? 'added' : 'changed'}</span> {t}</div>
      ))}
    </div>
  )
}

function NewContract({ projectId, initial, onDone }: { projectId: string; initial: { target: string; direction?: string } | null; onDone: () => void }) {
  const navigate = useNavigate()
  const { data: catalog } = useApi<{ nodes: { unique_id: string; name: string; resource_type: string; from_package?: boolean }[] }>(`/api/projects/${projectId}/catalog`)
  const [target, setTarget] = useState(initial?.target ?? '')
  const [direction, setDirection] = useState(initial?.direction ?? '')
  const [text, setText] = useState('')
  const [raw, setRaw] = useState(false)
  const [busy, setBusy] = useState(false)
  const [problems, setProblems] = useState<Problem[]>([])
  const [err, setErr] = useState<string | null>(null)
  const nodes = (catalog?.nodes ?? []).filter((n) => ['model', 'source', 'seed', 'snapshot'].includes(n.resource_type) && !n.from_package)
  const generate = async (t = target) => {
    setErr(null)
    try {
      const r = await api.post<{ yaml: string; problems: Problem[] }>(`/api/projects/${projectId}/contracts/generate`, { target: t, direction: direction || undefined })
      setText(r.yaml); setProblems(r.problems)
    } catch (e) { setErr((e as Error).message) }
  }
  const save = async () => {
    setErr(null)
    try {
      const r = await api.post<{ name: string }>(`/api/projects/${projectId}/contracts`, { yaml: text })
      onDone()
      navigate(`/p/${projectId}/contracts/${encodeURIComponent(r.name)}`)
    } catch (e) { setErr((e as Error).message) }
  }
  useEffect(() => {
    if (initial?.target) generate(initial.target)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initial?.target])
  const check = async () => {
    const r = await api.post<{ problems: Problem[] }>(`/api/projects/${projectId}/contracts/validate`, { yaml: text })
    setProblems(r.problems)
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h2>New contract</h2>
      <p className="hint">Eltmo drafts a contract from what it already knows: columns and types, not_null and unique tests, accepted values, sensitivity, owner and freshness. Review it, fill in the support channel, then save. It is written to <span className="mono">contracts/</span> in your workspace; commit it from the Git page.</p>
      <ErrorBox error={err} />
      <div className="row">
        <select style={{ flex: 3 }} value={target} onChange={(e) => setTarget(e.target.value)}>
          <option value="">Choose a model, source or seed…</option>
          {nodes.map((n) => <option key={n.unique_id} value={n.unique_id}>{n.name} ({n.resource_type})</option>)}
          {target.startsWith('dlt:') && <option value={target}>{target.slice(4)} (dlt pipeline)</option>}
        </select>
        <select style={{ flex: 1 }} value={direction} onChange={(e) => setDirection(e.target.value)}>
          <option value="">Direction: automatic</option>
          <option value="outbound">Outbound (we promise)</option>
          <option value="inbound">Inbound (we depend on)</option>
        </select>
        <button className="primary" disabled={!target} onClick={() => generate()}>Draft contract</button>
        <button onClick={onDone}>Close</button>
      </div>
      {text && (
        <>
          <div className="seg" role="group" aria-label="Edit as" style={{ margin: '12px 0' }}>
            <button className={raw ? '' : 'on'} aria-pressed={!raw} onClick={() => setRaw(false)}>Form</button>
            <button className={raw ? 'on' : ''} aria-pressed={raw} disabled={busy} onClick={() => setRaw(true)}>YAML</button>
          </div>
          {raw ? <textarea aria-label="Contract YAML" className="mono" rows={22} style={{ width: '100%' }} value={text} onChange={(e) => setText(e.target.value)} spellCheck={false} />
            : <ContractForm projectId={projectId} yaml={text} onYaml={setText} onBusy={setBusy} />}
          <Problems problems={problems} />
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button onClick={check} disabled={busy}>Validate</button>
            <button className="primary" onClick={save} disabled={busy}>Save contract</button>
          </div>
        </>
      )}
    </div>
  )
}

function SettingsPanel({ projectId, data, reload }: { projectId: string; data: Overview; reload: () => void }) {
  const { canProject } = useSession()
  const [err, setErr] = useState<string | null>(null)
  const s = data.settings
  const put = async (patch: Partial<ContractSettings>) => {
    try { await api.put(`/api/projects/${projectId}/contracts/settings`, patch); reload() } catch (e) { setErr((e as Error).message) }
  }
  const admin = canProject('admin')
  return (
    <div className="panel">
      <h2>Checks and alerts</h2>
      <ErrorBox error={err} />
      <div className="stack">
        <label className="row" style={{ gap: 8 }}><input type="checkbox" disabled={!admin} checked={s.enabled} onChange={(e) => put({ enabled: e.target.checked })} />Check every contract on a schedule</label>
        <div className="row">
          <div className="field"><label>Every (minutes)</label><input type="number" min={5} disabled={!admin} defaultValue={s.every_minutes} onBlur={(e) => put({ every_minutes: Number(e.target.value) })} /></div>
          <div className="field"><label>Check against</label>
            <select disabled={!admin} value={s.environment_id ?? ''} onChange={(e) => put({ environment_id: e.target.value ? Number(e.target.value) : null })}>
              <option value="">Every environment</option>
              {data.environments.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
            </select>
          </div>
        </div>
        <div className="field">
          <label>Alert channels (paged when an active contract is breached; change notices skip pagers)</label>
          {data.channels.length === 0 && <span className="sub">No channels yet. Add one under <Link to={`/p/${projectId}/alerts`}>Alerts and SLAs</Link>.</span>}
          {data.channels.map((c) => (
            <label key={c.id} className="row" style={{ gap: 8 }}>
              <input type="checkbox" disabled={!admin} checked={s.channel_ids.includes(c.id)}
                onChange={(e) => put({ channel_ids: e.target.checked ? [...s.channel_ids, c.id] : s.channel_ids.filter((x) => x !== c.id) })} />
              {c.name} <span className="sub">{c.kind}</span>
            </label>
          ))}
        </div>
        <label className="row" style={{ gap: 8 }}><input type="checkbox" disabled={!admin} checked={s.notify_consumers} onChange={(e) => put({ notify_consumers: e.target.checked })} />Name registered consumers in alerts and tell channels when a published contract changes</label>
        <label className="row" style={{ gap: 8 }}><input type="checkbox" disabled={!admin} checked={s.block_ci} onChange={(e) => put({ block_ci: e.target.checked })} />A pull request that breaks an active contract needs a project admin (shown on the Pull request CI page)</label>
        <p className="hint">Contracts are ODCS files in <span className="mono">contracts/</span>. {data.cli ? 'The datacontract CLI is installed, so you can lint and export contracts from each contract page.' : 'Install datacontract-cli on the server (pip install datacontract-cli) to lint contracts and export them as SQL, JSON Schema, dbt and more.'}</p>
      </div>
    </div>
  )
}

export default function Contracts() {
  const { projectId = '' } = useParams()
  const { can } = useSession()
  const { canEdit, reason } = useFileEditing()
  const { data, error, reload, loading } = useApi<Overview>(`/api/projects/${projectId}/contracts`)
  const [tab, setTab] = useState<'contracts' | 'coverage' | 'settings'>('contracts')
  const [creating, setCreating] = useState<{ target: string; direction?: string } | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [filter, setFilter] = useState('')
  const checkAll = async () => {
    setBusy(true); setErr(null)
    try { await api.post(`/api/projects/${projectId}/contracts/check`, {}); reload() } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const remove = async (r: ContractRow) => {
    if (!window.confirm(`Delete the contract ${r.name}${r.consumers ? ` (${r.consumers} consumers will lose their sign-ups)` : ''}? Its file is removed from your workspace; commit the deletion from the Git page. Its saved version history in Eltmo is removed too.`)) return
    setErr(null)
    try { await api.del(`/api/projects/${projectId}/contracts/${encodeURIComponent(r.name)}`); reload() } catch (e) { setErr((e as Error).message) }
  }
  const c = data?.counts
  const rows = (data?.contracts ?? []).filter((r) => !filter || [r.name, r.owner, r.team, r.domain, r.target].some((x) => (x ?? '').toLowerCase().includes(filter.toLowerCase())))
  const gaps = data ? data.coverage.models.length + data.coverage.sources.length + data.coverage.pipelines.length : 0
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Data contracts</h1>
          <p className="sub">What a team promises about a table, and what we rely on from upstream: columns, quality rules, freshness, owner and support. Open standard (ODCS), stored as YAML in the repo.</p>
        </div>
        <ActionBar>
          {can('developer') && <button onClick={checkAll} disabled={busy || !c?.contracts}>{busy ? 'Checking…' : 'Check all now'}</button>}
          {can('developer') && <button className="primary" onClick={() => { setCreating({ target: '' }); setTab('contracts') }}><Icon name="plus" size={14} /> New contract</button>}
        </ActionBar>
      </div>
      <EditNotice reason={can('developer') ? reason : null} />
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {c && (
        <div className="grid g4" style={{ marginBottom: 16 }}>
          <div className="panel stat"><div className="v">{c.contracts}</div><div className="l">Contracts{c.invalid ? ` (${c.invalid} unreadable)` : ''}</div></div>
          <div className="panel stat"><div className="v" style={c.breached ? { color: 'var(--bad)' } : undefined}>{c.breached}</div><div className="l">Breached</div></div>
          <div className="panel stat"><div className="v">{c.warning}</div><div className="l">With warnings</div></div>
          <div className="panel stat"><div className="v">{c.awaiting_ack}</div><div className="l">Consumers who must acknowledge a new version</div></div>
        </div>
      )}
      <div className="tabs">
        <button className={tab === 'contracts' ? 'on' : ''} onClick={() => setTab('contracts')}>Contracts</button>
        <button className={tab === 'coverage' ? 'on' : ''} onClick={() => setTab('coverage')}>Not covered yet{data ? ` (${gaps})` : ''}</button>
        <button className={tab === 'settings' ? 'on' : ''} onClick={() => setTab('settings')}>Settings</button>
      </div>
      {tab === 'contracts' && (
        <>
          {creating && <NewContract projectId={projectId} initial={creating} onDone={() => { setCreating(null); reload() }} />}
          {data && data.contracts.length > 0 && <div className="field" style={{ maxWidth: 320 }}><input placeholder="Filter by name, owner, team or domain" value={filter} onChange={(e) => setFilter(e.target.value)} /></div>}
          {data && (rows.length ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Contract</th><th>Direction</th><th>Status</th><th>Health ({data.environment})</th><th>Owner</th><th>Freshness</th><th>Consumers</th><th /></tr></thead>
                <tbody>
                  {rows.map((r) => r.error ? (
                    <tr key={r.file}><td><span className="mono">{r.file}</span></td><td colSpan={6} style={{ color: 'var(--bad)' }}>{r.error}<div className="hint">Fix it in the <Link to={`/p/${projectId}/develop?file=${encodeURIComponent(r.file)}`}>editor</Link>.</div></td></tr>
                  ) : (
                    <tr key={r.name}>
                      <td><Link to={`/p/${projectId}/contracts/${encodeURIComponent(r.name)}`}><b>{r.name}</b></Link> <span className="sub">v{r.version}</span>
                        <div className="hint">{r.columns} columns{r.target ? ` · ${r.target.replace(/^(model|source)\.[^.]+\./, '')}` : ''}{r.errors ? ` · ${r.errors} errors` : ''}</div></td>
                      <td><DirectionBadge value={r.direction} /></td>
                      <td><ContractStatus value={r.status} /></td>
                      <td><CheckStatus value={r.check?.status} />{r.check && <div className="hint">{r.check.summary.failed} failed · {r.check.summary.passed} passed · {fmtTime(r.check.checked_at)}</div>}</td>
                      <td>{r.owner ?? <span className="sub">no owner</span>}{r.team && <div className="hint">{r.team}</div>}</td>
                      <td>{r.freshness ?? <span className="sub">none</span>}</td>
                      <td>{r.consumers}{r.awaiting_ack > 0 && <span className="badge b-warn" style={{ marginLeft: 6 }}>{r.awaiting_ack} to acknowledge</span>}</td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        {canEdit && <Link to={`/p/${projectId}/contracts/${encodeURIComponent(r.name)}?tab=file`}><button>Edit</button></Link>}
                        {canEdit && <button className="ghost danger" onClick={() => remove(r)}>Delete</button>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : !loading && <Empty>{data.contracts.length ? 'No contract matches.' : <>No contracts yet. Start with a public or certified model: see <button className="icon" onClick={() => setTab('coverage')}>what is not covered</button>.</>}</Empty>)}
        </>
      )}
      {tab === 'coverage' && data && (
        <div className="stack">
          <p className="hint">Public and certified models are promises other teams build on. Sources and dlt pipelines are what you depend on. None of these has a contract yet.</p>
          <CoverageList title="Outbound: public or certified models" items={data.coverage.models.map((m) => ({ key: m.unique_id, target: m.unique_id, label: m.name, note: `${m.why}, ${m.readers} readers${m.owner ? `, owner ${m.owner}` : ', no owner'}`, direction: 'outbound' }))} onPick={(t, d) => { setCreating({ target: t, direction: d }); setTab('contracts') }} can={can('developer')} />
          <CoverageList title="Inbound: sources" items={data.coverage.sources.map((s) => ({ key: s.unique_id, target: s.unique_id, label: s.name, note: `${s.readers} models read it${s.freshness ? ', has a freshness rule' : ''}`, direction: 'inbound' }))} onPick={(t, d) => { setCreating({ target: t, direction: d }); setTab('contracts') }} can={can('developer')} />
          <CoverageList title="Inbound: dlt pipelines" items={data.coverage.pipelines.map((p) => ({ key: p.target, target: p.target, label: p.name, note: 'ingestion pipeline', direction: 'inbound' }))} onPick={(t, d) => { setCreating({ target: t, direction: d }); setTab('contracts') }} can={can('developer')} />
          {gaps === 0 && <Empty>Everything that should have a contract has one.</Empty>}
        </div>
      )}
      {tab === 'settings' && data && <SettingsPanel projectId={projectId} data={data} reload={reload} />}
    </>
  )
}

function CoverageList({ title, items, onPick, can }: { title: string; items: { key: string; target: string; label: string; note: string; direction: string }[]; onPick: (t: string, d: string) => void; can: boolean }) {
  const [all, setAll] = useState(false)
  if (!items.length) return null
  const shown = all ? items : items.slice(0, 8)
  return (
    <div className="panel">
      <h2>{title} ({items.length})</h2>
      <div className="table-wrap">
        <table>
          <tbody>
            {shown.map((i) => (
              <tr key={i.key}>
                <td><b>{i.label}</b><div className="hint">{i.note}</div></td>
                <td style={{ textAlign: 'right' }}>{can && <button onClick={() => onPick(i.target, i.direction)}>Create contract</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {items.length > 8 && <button className="ghost" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${items.length}`}</button>}
    </div>
  )
}

