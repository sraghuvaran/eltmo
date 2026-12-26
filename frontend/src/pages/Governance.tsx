import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, qs, type NodeSummary } from '../api'
import { useSession } from '../components/auth'
import { BulkBar, useBulk, type BulkFields } from '../components/BulkEdit'
import Combobox from '../components/Combobox'
import { StewardshipPanel } from '../components/Stewardship'
import SensitiveReach from '../components/SensitiveReach'
import { DomainsPanel } from './Domain'
import { DomainLink } from '../components/Terms'
import { CertBadge, Empty, ErrorBox, SensitivityBadge, fmtDay, shortId, useApi, Loading } from '../components/common'

interface GovModel {
  unique_id: string; name: string; owner: string | null; team: string | null; domain: string | null
  certification: 'certified' | 'draft' | 'deprecated'; access: string | null; contract_enforced: boolean
  tests: number; readers: number; ready_to_certify: boolean; gaps: string[]
  sensitive_columns: { column: string; level: string; declared: boolean; derived: boolean }[]
  issues: { kind: string; text: string }[]
}
interface GovSettings { mask: boolean; masked_levels: string[]; require_owner: boolean; require_team: boolean; require_domain: boolean; require_breaking_approval: boolean; email_people: boolean; unmask_team_ids: number[]; unmask_user_ids: number[] }
interface GovOverview {
  built: boolean; settings: GovSettings; models: GovModel[]
  counts: Record<string, number>
  domains: { domain: string; models: number }[]
}
interface Suggestion { unique_id: string; model: string; column: string; level: string; reason: string }

interface People { users: { id: number; username: string; name: string | null; admin: boolean }[]; teams: { id: number; name: string; members: number }[]; email: boolean }
const LEVELS = ['pii', 'restricted', 'confidential', 'internal']

/** Which levels are masked and who sees the real values. Admins choose; everybody else reads it. */
function Masking({ projectId, settings, save }: { projectId: string; settings: GovSettings; save: (patch: Partial<GovSettings>) => void }) {
  const { canProject } = useSession()
  const admin = canProject('admin')
  const { data: people } = useApi<People>(admin ? `/api/projects/${projectId}/access/people` : null)
  const known = new Set((people?.users ?? []).map((u) => u.id))
  return (
    <div className="stack">
      <div className="row" role="group" aria-label="Masked levels" style={{ gap: 12, flexWrap: 'wrap' }}>
        {LEVELS.map((l) => (
          <label key={l} className="row" style={{ gap: 6 }}>
            <input type="checkbox" disabled={!admin || !settings.mask} checked={settings.masked_levels.includes(l)}
              onChange={(e) => save({ masked_levels: e.target.checked ? [...settings.masked_levels, l] : settings.masked_levels.filter((x) => x !== l) })} />
            <SensitivityBadge level={l} />
          </label>
        ))}
      </div>
      {admin && people && (
        <>
          <div className="field"><label>Teams that see the real values</label>
            <Combobox multiple ariaLabel="Teams that see the real values" placeholder="No team" value={settings.unmask_team_ids.map(String)}
              onChange={(v) => save({ unmask_team_ids: v.map(Number) })}
              options={people.teams.map((t) => ({ value: String(t.id), label: t.name, hint: `${t.members} ${t.members === 1 ? 'person' : 'people'}` }))} /></div>
          <div className="field"><label>People who see the real values</label>
            <Combobox multiple ariaLabel="People who see the real values" placeholder="Nobody else" value={settings.unmask_user_ids.filter((i) => known.has(i)).map(String)}
              onChange={(v) => save({ unmask_user_ids: v.map(Number) })}
              options={people.users.filter((u) => !u.admin).map((u) => ({ value: String(u.id), label: u.name || u.username, hint: u.username }))} />
            <div className="hint">Project admins always see them.</div></div>
        </>
      )}
      <div className="hint">A model also hides what is sensitive in the tables it is built from. Tag its own column public or internal when it no longer holds sensitive data.</div>
      {admin && settings.email_people && people && !people.email && <div className="hint">Email is not set up yet, so nobody is emailed. An admin of the install can do it under Settings, Email.</div>}
    </div>
  )
}

function Ownership({ projectId }: { projectId: string }) {
  const base = `/api/projects/${projectId}`
  const { data, error: loadErr, reload } = useApi<GovOverview>(`${base}/governance`)
  const [sample, setSample] = useState(false)
  const { data: sugg, reload: reloadSugg, loading } = useApi<{ suggestions?: Suggestion[]; dismissed?: { unique_id: string; model: string; column: string; by: string | null; at: string }[]; errors?: { unique_id: string; error: string }[] }>(`${base}/governance/suggestions${qs({ sample })}`, [sample])
  const { can, canProject } = useSession()
  const [err, setErr] = useState<string | null>(null)
  const [ticked, setTicked] = useState<Set<string>>(new Set())
  const [marked, setMarked] = useState<Set<string>>(new Set())
  const bulk = useBulk(projectId, () => { reload(); reloadSugg() })
  const [only, setOnly] = useState<'issues' | 'all'>('issues')
  if (loadErr && !data) return <div className="panel" style={{ marginBottom: 16 }}><ErrorBox error={`Could not load governance: ${loadErr}`} /><button onClick={reload}>Try again</button></div>
  if (!data) return <div className="panel" style={{ marginBottom: 16 }}><p className="sub">Loading ownership and sensitivity…</p></div>
  if (!data.built) return <div className="panel" style={{ marginBottom: 16 }}><Empty>Nothing is built yet. Run <span className="mono">dbt docs generate</span> (or build the project) so ownership and sensitive data can be read from the manifest.</Empty></div>
  const c = data.counts
  const link = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  const suggestions = sugg?.suggestions ?? []
  const key = (s: { unique_id: string; column: string }) => `${s.unique_id}::${s.column}`
  const chosen = suggestions.filter((s) => marked.has(key(s)))
  const flip = (set: typeof setTicked, k: string) => set((old) => { const next = new Set(old); if (!next.delete(k)) next.add(k); return next })
  const tag = async (list: Suggestion[]) => {
    const columns: Record<string, Record<string, string>> = {}
    list.forEach((s) => { (columns[s.unique_id] ??= {})[s.column] = s.level })
    if (await bulk.save(Object.entries(columns).map(([uid, c]) => ({ uid, columns: c })))) setMarked(new Set())
  }
  const wave = async (list: { unique_id: string; column: string }[], dismissed = true) => {
    setErr(null)
    try {
      await api.post(`${base}/todo/not-sensitive`, { columns: list.map((s) => ({ unique_id: s.unique_id, column: s.column })), dismissed })
      setMarked(new Set()); reloadSugg()
    } catch (e) { setErr((e as Error).message) }
  }
  const setting = async (patch: Partial<GovSettings>) => {
    try { await api.put(`${base}/governance/settings`, patch); reload() } catch (e) { setErr((e as Error).message) }
  }
  const shown = data.models.filter((m) => only === 'all' || m.issues.length)
  const picked = shown.filter((m) => ticked.has(m.unique_id))
  const change = async (fields: BulkFields) => {
    const ok = await bulk.save(picked.map((m) => ({ uid: m.unique_id })), fields)
    if (ok) setTicked(new Set())
    return ok
  }
  return (
    <>
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{c.unowned}</div><div className="l">Models without an owner (of {c.models})</div></div>
        <div className="panel stat"><div className="v">{c.certified} / {c.draft} / {c.deprecated}</div><div className="l">Certified / draft / deprecated</div></div>
        <div className="panel stat"><div className="v">{c.with_sensitive_data}</div><div className="l">Models with sensitive data ({c.untagged_sensitive} untagged)</div></div>
        <div className="panel stat"><div className="v">{c.public_without_contract}</div><div className="l">Public models without a contract</div></div>
      </div>
      <ErrorBox error={err} />
      {bulk.message}
      <div className="grid g2" style={{ marginBottom: 16 }}>
        <div className="panel">
          <h2>Suggested sensitive columns</h2>
          <p className="hint">Untagged columns of models and raw source tables that look like personal or confidential data, from their names{sample ? ' and a sample of their values' : ''}. Tag them, or say they are not sensitive so they are not suggested again.{bulk.mode === 'yaml' ? ' Tags are written to the YAML file that describes the table.' : bulk.mode === 'app' ? ' Tags are saved in the app, on top of the YAML.' : ''}</p>
          <label className="row" style={{ gap: 6, flexWrap: 'nowrap', alignItems: 'flex-start' }}>
            <input type="checkbox" checked={sample} onChange={(e) => setSample(e.target.checked)} />
            Also check a sample of values (reads up to 50 rows per table from the warehouse; values are never stored)
          </label>
          {loading && <p className="sub">Looking…</p>}
          {sugg && (suggestions.length ? (
            <>
              {chosen.length > 0 && (
                <div className="row" style={{ marginBottom: 8 }}>
                  <b>{chosen.length} ticked</b>
                  {bulk.mode && <button className="primary" disabled={bulk.busy} onClick={() => tag(chosen)}>Tag as suggested</button>}
                  <button onClick={() => wave(chosen)}>Not sensitive</button>
                </div>
              )}
              <div className="table-wrap" style={{ maxHeight: 320 }}>
                <table>
                  <tbody>
                    {suggestions.map((s) => (
                      <tr key={key(s)}>
                        {can('steward') && <td style={{ width: 28 }}><input type="checkbox" aria-label={`Tick ${s.model}.${s.column}`} checked={marked.has(key(s))} onChange={() => flip(setMarked, key(s))} /></td>}
                        <td><Link to={link(s.unique_id)}>{s.model}</Link>.<b className="mono">{s.column}</b><div className="hint">{s.reason}</div></td>
                        <td><SensitivityBadge level={s.level} /></td>
                        <td>{can('steward') && <div className="row" style={{ gap: 6, justifyContent: 'flex-end' }}>
                          {bulk.mode && <button disabled={bulk.busy} onClick={() => tag([s])}>Tag as {s.level}</button>}
                          <button className="ghost" onClick={() => wave([s])}>Not sensitive</button>
                        </div>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : <Empty>Nothing looks sensitive and untagged.</Empty>)}
          {!!sugg?.dismissed?.length && (
            <details style={{ marginTop: 8 }}>
              <summary>{sugg.dismissed.length} marked as not sensitive</summary>
              {sugg.dismissed.map((d) => (
                <div key={key(d)} className="spread" style={{ marginTop: 6 }}>
                  <span><span className="mono">{d.model}.{d.column}</span> <span className="sub">{d.by ?? 'someone'}, {fmtDay(d.at)}</span></span>
                  {can('steward') && <button className="ghost" onClick={() => wave([d], false)}>Suggest again</button>}
                </div>
              ))}
            </details>
          )}
          {!!sugg?.errors?.length && <p className="hint">Could not sample {sugg.errors.length} table(s), for example because they are not built yet.</p>}
        </div>
        <div className="panel">
          <h2>Rules</h2>
          {data.settings && (
            <div className="stack">
              {([
                ['mask', 'Mask sensitive columns wherever data is shown'],
                ['require_owner', 'Every model needs an owner'],
                ['require_team', 'Every model needs a team'],
                ['require_domain', 'Every model needs a domain'],
                ['require_breaking_approval', 'Breaking changes to public or contracted models need a project admin in CI'],
                ['email_people', 'Email owners, readers and contract consumers about deprecations and contract changes'],
              ] as [keyof GovSettings, string][]).map(([k, label]) => (
                <label key={k} className="row" style={{ gap: 8, flexWrap: 'nowrap', alignItems: 'flex-start' }}>
                  <input type="checkbox" checked={!!data.settings[k]} disabled={!canProject('admin')} onChange={(e) => setting({ [k]: e.target.checked })} />
                  {label}
                </label>
              ))}
              <h3 style={{ marginBottom: 0 }}>What is masked</h3>
              <Masking projectId={projectId} settings={data.settings} save={setting} />
            </div>
          )}
          <h3 style={{ marginTop: 14 }}>Domains</h3>
          <div className="row">{data.domains.map((d) => <span key={d.domain} className="badge">{d.domain}: {d.models}</span>)}</div>
        </div>
      </div>
      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="spread">
          <h2>Ownership, certification and sensitivity</h2>
          <span className="row">
            <button className={only === 'issues' ? 'on' : 'ghost'} onClick={() => setOnly('issues')}>Needs attention ({data.models.filter((m) => m.issues.length).length})</button>
            <button className={only === 'all' ? 'on' : 'ghost'} onClick={() => setOnly('all')}>All models</button>
          </span>
        </div>
        <div className="table-wrap" style={{ maxHeight: 460 }}>
          <table>
            <thead><tr>{bulk.mode && <th style={{ width: 28 }}><input type="checkbox" aria-label="Tick every model" checked={shown.length > 0 && picked.length === shown.length} onChange={() => setTicked(picked.length === shown.length ? new Set() : new Set(shown.map((m) => m.unique_id)))} /></th>}<th>Model</th><th>Owner</th><th>Team</th><th>Domain</th><th>Status</th><th>Sensitive</th><th>What to fix</th></tr></thead>
            <tbody>
              {shown.map((m) => (
                <tr key={m.unique_id}>
                  {bulk.mode && <td><input type="checkbox" aria-label={`Tick ${m.name}`} checked={ticked.has(m.unique_id)} onChange={() => flip(setTicked, m.unique_id)} /></td>}
                  <td><Link to={link(m.unique_id)}>{m.name}</Link><div className="row" style={{ gap: 4 }}>{m.access === 'public' && <span className="badge b-ok">public</span>}{m.contract_enforced && <span className="badge b-accent">contract</span>}</div></td>
                  <td>{m.owner ?? <span className="sub">–</span>}</td>
                  <td>{m.team ?? <span className="sub">–</span>}</td>
                  <td>{m.domain ? <DomainLink projectId={projectId} name={m.domain} plain /> : <span className="sub">–</span>}</td>
                  <td><CertBadge value={m.certification} /></td>
                  <td>{m.sensitive_columns.slice(0, 3).map((s) => <div key={s.column}><span className="mono">{s.column}</span> <SensitivityBadge level={s.level} inherited={!s.declared} derived={s.derived} /></div>)}{m.sensitive_columns.length > 3 && <span className="sub">+{m.sensitive_columns.length - 3} more</span>}</td>
                  <td style={{ fontSize: 12 }}>{m.issues.map((i) => <div key={i.text}>{i.text}</div>)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {shown.length === 0 && <Empty>Every model passes the rules.</Empty>}
        </div>
      </div>
      <BulkBar projectId={projectId} count={picked.length} bulk={bulk} onApply={change} onClear={() => setTicked(new Set())} />
      <SensitiveReach projectId={projectId} />
      <DomainsPanel projectId={projectId} />
      <StewardshipPanel projectId={projectId} />
    </>
  )
}

interface Mesh {
  groups: { name: string; owner: { name?: string; email?: string }; description?: string; models: string[] }[]
  models: NodeSummary[]
  cross_group_refs: { from: string; to: string; from_group: string; to_group: string | null; access: string; allowed: boolean }[]
}

export default function Governance() {
  const { projectId } = useParams()
  const { data: mesh, error: meshErr, reload: reloadMesh } = useApi<Mesh>(`/api/projects/${projectId}/mesh`)
  const { data: cat, error: catErr, reload: reloadCat } = useApi<{ nodes: NodeSummary[] }>(`/api/projects/${projectId}/catalog`)
  if (!mesh || !cat) {
    const err = meshErr || catErr
    return err
      ? <div className="panel"><ErrorBox error={`Could not load the governance page: ${err}`} /><button onClick={() => { reloadMesh(); reloadCat() }}>Try again</button></div>
      : <Loading />
  }
  const link = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  const metrics = cat.nodes.filter((n) => n.resource_type === 'metric')
  const semantic = cat.nodes.filter((n) => n.resource_type === 'semantic_model')
  const models = mesh.models ?? []
  const count = (f: (m: NodeSummary) => boolean) => models.filter(f).length
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Governance & metrics</h1>
          <div className="sub">Ownership, sensitive data, certification, dbt Mesh groups, access and contracts, and the semantic layer (MetricFlow) definitions.</div>
        </div>
      </div>
      <Ownership projectId={projectId!} />
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{(mesh.groups ?? []).length}</div><div className="l">Groups</div></div>
        <div className="panel stat"><div className="v">{count((m) => m.access === 'public')}</div><div className="l">Public models</div></div>
        <div className="panel stat"><div className="v">{count((m) => !!m.contract_enforced)} / {models.length}</div><div className="l">Models with enforced contracts</div></div>
        <div className="panel stat"><div className="v">{metrics.length}</div><div className="l">Metrics</div></div>
      </div>
      <div className="grid g2">
        <div className="panel">
          <h2>Groups</h2>
          {(mesh.groups ?? []).length ? (mesh.groups ?? []).map((g) => (
            <div key={g.name} style={{ marginBottom: 12 }}>
              <div className="row"><b>{g.name}</b><span className="sub">{g.owner?.name}{g.owner?.email ? ` · ${g.owner.email}` : ''}</span></div>
              <div className="row" style={{ marginTop: 4 }}>
                {g.models.map((m) => <Link key={m} to={link(m)} className="badge b-info">{shortId(m)}</Link>)}
              </div>
            </div>
          )) : <p className="sub">No groups defined. Groups let you set an owner and restrict who can ref private models.</p>}
          <h2 style={{ marginTop: 16 }}>References across groups</h2>
          {(mesh.cross_group_refs ?? []).length ? (
            <table><tbody>
              {(mesh.cross_group_refs ?? []).map((r) => (
                <tr key={r.from + r.to}>
                  <td className="mono"><Link to={link(r.to)}>{shortId(r.to)}</Link> ({r.to_group ?? 'no group'})</td>
                  <td>refs</td>
                  <td className="mono"><Link to={link(r.from)}>{shortId(r.from)}</Link> ({r.from_group})</td>
                  <td><span className={`badge ${r.allowed ? 'b-ok' : 'b-bad'}`}>{r.access}</span></td>
                </tr>
              ))}
            </tbody></table>
          ) : <p className="sub">None.</p>}
        </div>
        <div className="panel">
          <h2>Models</h2>
          <div className="table-wrap" style={{ maxHeight: 420 }}>
            <table>
              <thead><tr><th>Model</th><th>Group</th><th>Access</th><th>Contract</th><th>Version</th></tr></thead>
              <tbody>
                {models.map((m) => (
                  <tr key={m.unique_id}>
                    <td><Link to={link(m.unique_id)}>{m.name}</Link></td>
                    <td>{m.group ?? <span className="sub">–</span>}</td>
                    <td><span className={`badge ${m.access === 'public' ? 'b-ok' : m.access === 'private' ? 'b-warn' : ''}`}>{m.access ?? 'protected'}</span></td>
                    <td>{m.contract_enforced ? <span className="badge b-accent">enforced</span> : <span className="sub">–</span>}</td>
                    <td>{m.version != null ? `v${m.version}` : '–'}{m.deprecation_date ? ' (deprecated)' : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
      <div className="panel">
        <h2>Metrics</h2>
        {metrics.length ? (
          <div className="table-wrap">
            <table>
              <thead><tr><th>Metric</th><th>Type</th><th>Description</th></tr></thead>
              <tbody>
                {metrics.map((m) => (
                  <tr key={m.unique_id}><td><Link to={link(m.unique_id)}>{m.label ?? m.name}</Link> <span className="sub mono">{m.name}</span></td><td><span className="badge b-info">{m.metric_type}</span></td><td>{m.description || '–'}</td></tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <Empty>No metrics defined yet.</Empty>}
        {semantic.length > 0 && (
          <p className="sub" style={{ marginTop: 12 }}>
            Semantic models: {semantic.map((s) => <Link key={s.unique_id} to={link(s.unique_id)} style={{ marginRight: 8 }}>{s.name}</Link>)}
          </p>
        )}
        <p className="hint">Put these together on the <Link to={`/p/${projectId}/metrics`}>Explore</Link> page.</p>
      </div>
    </>
  )
}
