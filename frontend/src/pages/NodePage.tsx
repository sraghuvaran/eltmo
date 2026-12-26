import Lineage from './Lineage'
import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useOutletContext, useParams } from 'react-router-dom'
import { api, qs, type ColumnEdge, type NodeDetail, type NodeLabels, type Project } from '../api'
import ProfilePanel from '../components/profile'
import { EntityHealthPanel, healthTarget } from '../components/EntityHealth'
import { CertBadge, ErrorBox, HealthBadge, SensitivityBadge, Status, TypeBadge, fmtDay, fmtSecs, fmtTime, shortId, useApi, Pending } from '../components/common'
import { DomainLink } from '../components/Terms'
import GovernanceEditor from '../components/GovernanceEditor'
import type { Override } from '../components/Stewardship'
import DescriptionEditor from '../components/DescriptionEditor'
import Markdown from '../components/Markdown'
import { useSession } from '../components/auth'
import { ActionBar } from '../components/ui'

interface GovRow {
  unique_id: string
  gaps: string[]
  ready_to_certify: boolean
  deprecated_parents: string[]
  review?: { at: string; by: string | null; due: string; overdue: boolean } | null
  sensitive_columns: { column: string; level: string; declared: boolean; derived: boolean; inherited_from: { unique_id: string; column: string }[] }[]
}

/** One page per model: opening another one starts clean, without the open editor or saved message of the last. */
export default function NodePage() {
  const { projectId, uid = '' } = useParams()
  return <NodeView key={`${projectId}/${uid}`} />
}

function NodeView() {
  const { projectId, uid = '' } = useParams()
  const navigate = useNavigate()
  const base = `/api/projects/${projectId}`
  const { data: n, error, reload } = useApi<NodeDetail>(`${base}/catalog/node${qs({ uid })}`)
  const { data: contractsFor } = useApi<{ name: string; version: string; status: string; direction: string; check: string | null }[]>(`${base}/contracts/for-node${qs({ uid })}`)
  const { can } = useSession()
  const { data: productsFor } = useApi<{ name: string; title: string; status: string }[]>(`${base}/products/for-node${qs({ uid })}`)
  const { data: depFor } = useApi<{ announced: { remove_after: string; replaced_by: string | null; reason: string | null } | null; reads_deprecated: { unique_id: string; name: string; remove_after: string; replaced_by: string | null }[] }>(`${base}/deprecations/for-node${qs({ uid })}`)
  const { data: usageFor } = useApi<{ queries: number; users: { user: string }[]; tracking_since: string | null }>(can('developer') ? `${base}/usage/node${qs({ uid, days: 30 })}` : null)
  const { data: colLineage } = useApi<{ inputs: ColumnEdge[]; outputs: ColumnEdge[]; warning?: string }>(
    `${base}/lineage/model-columns${qs({ uid })}`,
  )
  const { data: gov, reload: reloadGov } = useApi<{ models: GovRow[] }>(`${base}/governance`)
  // Staging/Production checkouts are read-only. Until the project has loaded we do not know, so no edit button shows yet.
  const project = useOutletContext<{ project?: Project }>()?.project
  const roEnv = !!project?.read_only
  const [editingDocs, setEditingDocs] = useState(false)
  const [shown, setShown] = useState<{ description: string; columns: Record<string, string> } | null>(null)
  const [editing, setEditing] = useState(false)
  const [editingApp, setEditingApp] = useState(false)
  const { data: overrides, reload: reloadOverrides } = useApi<Override[]>(can('viewer') ? `${base}/metadata/overrides` : null)
  const [saved, setSaved] = useState<string | null>(null)
  const [savedInApp, setSavedInApp] = useState(false)
  // tags, group and access as just saved: shown until dbt has read the files again
  const [fresh, setFresh] = useState<NodeLabels | null>(null)
  const [reading, setReading] = useState<{ state: 'on' | 'done' | 'failed'; run?: number; error?: string } | null>(null)
  const visit = useRef(0)
  useEffect(() => () => { visit.current++ }, [uid, projectId])
  const [revertErr, setRevertErr] = useState<string | null>(null)
  const [picked, setTab] = useState('columns')
  const tabsRef = useRef<HTMLDivElement>(null)
  // on a phone the box that leads here is below the tabs, so also bring them into view
  const seeChecks = () => { setTab('health'); requestAnimationFrame(() => tabsRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })) }
  const [preview, setPreview] = useState<{ columns: string[]; rows: Record<string, unknown>[]; masked?: string[] } | string | null>(null)

  if (error) return <ErrorBox error={error} />
  if (!n) return <Pending error={error} />
  const row = gov?.models?.find((m) => m.unique_id === uid)
  const mine = (overrides ?? []).filter((o) => o.key === uid || o.key.startsWith(`${uid}::`))
  /** The Catalog shows what dbt last read, so have dbt read the changed YAML and then load the page again. */
  const readAgain = async () => {
    const here = visit.current
    const still = () => here === visit.current
    setReading({ state: 'on' })
    let run: number | undefined
    try {
      const now = await api.get<NodeLabels>(`${base}/catalog/node/labels${qs({ uid })}`)
      if (still()) setFresh(now)
      run = (await api.post<{ id: number }>(`${base}/runs/command`, { text: 'parse' })).id
      let status = 'running'
      while (still() && ['running', 'queued'].includes(status)) {
        await new Promise((r) => setTimeout(r, 1500))
        status = (await api.get<{ status: string }>(`/api/runs/${run}`)).status
      }
      if (!still()) return
      if (status !== 'success') return setReading({ state: 'failed', run })
      await reload()
      if (!still()) return
      reloadGov()
      setFresh(null)
      setReading({ state: 'done' })
    } catch (e) {
      if (still()) setReading({ state: 'failed', run, error: (e as Error).message })
    }
  }
  const stillRight = async () => {
    try { await api.post(`${base}/todo/review`, { what: 'node', keys: [uid] }); reloadGov() } catch (e) { setRevertErr((e as Error).message) }
  }
  const revert = async (o: Override) => {
    try {
      await api.post(`${base}/metadata/clear`, { kind: o.kind, key: o.key, field: o.field })
      reloadOverrides(); reloadGov(); reload()
    } catch (e) {
      setRevertErr((e as Error).message)
    }
  }
  const sens = new Map((row?.sensitive_columns ?? []).map((c) => [c.column, c]))
  const link = (id: string) => `/p/${projectId}/catalog/${encodeURIComponent(id)}`
  const loadPreview = async () => {
    setPreview('loading')
    try {
      setPreview(await api.get(`${base}/catalog/preview${qs({ uid })}`))
    } catch (e) {
      setPreview((e as Error).message)
    }
  }
  const problems = n.health?.problems ?? []
  const description = shown?.description ?? n.description
  const group = fresh ? fresh.group.value : n.group
  const accessNow = fresh?.access ? fresh.access.value : n.access
  const canLabel = ['model', 'seed', 'snapshot', 'source'].includes(n.resource_type) && can('developer') && !!project && !roEnv
  const children = n.children.filter((c) => !c.startsWith('test.'))
  const tabs = [
    ['columns', `Columns (${n.columns.length})`],
    ['health', 'Data health'],
    ['lineage', 'Lineage'],
    ['code', 'Code'],
    ['preview', 'Data preview'],
    ['profile', 'Profile and quality'],
    ['history', `Runs (${n.history.length})`],
    ['details', 'Details'],
  ].filter(([k]) => (k === 'columns' ? n.columns.length > 0 || !!n.relation_name : k === 'lineage' ? ['model', 'seed', 'snapshot', 'source'].includes(n.resource_type) : k === 'health' ? ['model', 'seed', 'snapshot', 'source', 'exposure'].includes(n.resource_type) : k === 'preview' ? !!n.relation_name : k === 'code' ? !!n.raw_code : k === 'profile' ? ['model', 'seed', 'snapshot', 'source'].includes(n.resource_type) : k === 'history' ? !['metric', 'semantic_model'].includes(n.resource_type) || n.history.length > 0 : true))
  const tab = tabs.some(([k]) => k === picked) ? picked : tabs[0][0] // a metric has no columns: start on what it does have

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{n.label ?? n.name}</h1>
          {description && <div className="lead"><Markdown text={description} projectId={projectId} /></div>}
          <div className="sub mono">{n.relation_name ?? n.unique_id}</div>
          <div className="row" style={{ marginTop: 8, gap: 5 }}>
            <TypeBadge value={n.resource_type} />
            {n.materialized && <span className="badge">{n.materialized}</span>}
            {accessNow && n.resource_type === 'model' && <span className="badge b-ok">{accessNow}</span>}
            {group && <span className="badge b-info">group: {group}</span>}
            {n.contract_enforced && <span className="badge b-accent">contract enforced</span>}
            <CertBadge value={n.certification} />
            <button className="bare" onClick={seeChecks} title="Why this status"><HealthBadge value={n.health} /></button>
            {(contractsFor ?? []).map((c) => (
              <Link key={c.name} to={`/p/${projectId}/contracts/${encodeURIComponent(c.name)}`} className={`badge ${c.check === 'breached' ? 'b-bad' : c.check === 'warning' ? 'b-warn' : c.check === 'healthy' ? 'b-ok' : 'b-info'}`} title={`Data contract ${c.name}: ${c.status}, ${c.check ?? 'not checked'}`}>
                {c.direction === 'inbound' ? '↓' : '↑'} contract v{c.version}
              </Link>
            ))}
            {(productsFor ?? []).map((p) => <Link key={p.name} to={`/p/${projectId}/products/${encodeURIComponent(p.name)}`} className="badge b-info" title={`Part of the data product ${p.title}`}>product: {p.title}</Link>)}
            {(fresh ? fresh.tags.map((t) => t.name) : n.tags).map((t) => <span key={t} className="badge">#{t}</span>)}
            {canLabel && !editing && n.resource_type !== 'source' && <button className="ghost" onClick={() => setEditing(true)} title="Change its tags, group, access or status">Edit labels</button>}
          </div>
        </div>
        <ActionBar>
          <button onClick={() => navigate(`/p/${projectId}/lineage${qs({ focus: uid })}`)}>View lineage</button>
          
          {['model', 'seed', 'snapshot'].includes(n.resource_type) && can('developer') && !!project && !roEnv && <button onClick={() => setEditingDocs(true)}>Edit docs</button>}
          {canLabel && <button onClick={() => setEditing(true)}>Edit details</button>}
          {['model', 'source'].includes(n.resource_type) && can('steward') && !!project && (roEnv || !can('developer')) && <button onClick={() => setEditingApp(true)}>Edit details</button>}
          {['model', 'seed', 'snapshot'].includes(n.resource_type) && can('developer') && !!project && !roEnv && !depFor?.announced && <button onClick={() => navigate(`/p/${projectId}/deprecations${qs({ uid })}`)}>Deprecate…</button>}
          {n.path && can('developer') && <button className="primary" onClick={() => navigate(`/p/${projectId}/develop${qs({ file: n.path })}`)}>Edit</button>}
        </ActionBar>
      </div>
      {n.certification === 'deprecated' && (
        <div className="error" style={{ marginBottom: 12 }}>
          This model is deprecated{n.deprecation_date ? ` and retires on ${n.deprecation_date}` : ''}.
          {depFor?.announced?.replaced_by ? <> Use <b>{depFor.announced.replaced_by}</b> instead.</> : ' Do not build new things on it.'}
          {depFor?.announced?.reason ? ` ${depFor.announced.reason}` : ''} <Link to={`/p/${projectId}/deprecations`}>See who is affected</Link>
        </div>
      )}
      {!!depFor?.reads_deprecated.length && (
        <div className="error" style={{ marginBottom: 12 }}>
          It reads {depFor.reads_deprecated.map((d) => `${d.name} (removed after ${d.remove_after}${d.replaced_by ? `, use ${d.replaced_by}` : ''})`).join('; ')}.
        </div>
      )}
      {row?.review && (
        <div className="row sub" style={{ marginBottom: 8, gap: 8 }}>
          <span>{row.review.by ? `Certified, last looked at on ${fmtDay(row.review.at)} by ${row.review.by}.` : 'Certified.'} {row.review.overdue ? <b>It was due for another look on {fmtDay(row.review.due)}.</b> : `Next look by ${fmtDay(row.review.due)}.`}</span>
          {can('steward') && <button className="ghost" onClick={stillRight}>Still right</button>}
        </div>
      )}
      {usageFor && ['model', 'seed', 'snapshot', 'source'].includes(n.resource_type) && (
        <div className="sub" style={{ marginBottom: 8 }}>
          {usageFor.queries ? `Queried ${usageFor.queries} time${usageFor.queries === 1 ? '' : 's'} in the last 30 days${usageFor.users.length ? ` by ${usageFor.users.length} ${usageFor.users.length === 1 ? 'person' : 'people'}` : ''}.` : usageFor.tracking_since ? 'Not queried in the last 30 days.' : 'Usage is not tracked yet.'} <Link to={`/p/${projectId}/usage`}>Usage</Link>
        </div>
      )}
      {!!row?.deprecated_parents.length && (
        <div className="error" style={{ marginBottom: 12 }}>
          It reads deprecated {row.deprecated_parents.length === 1 ? 'model' : 'models'}: {row.deprecated_parents.map((p) => <Link key={p} to={link(p)} className="mono" style={{ marginRight: 8 }}>{shortId(p)}</Link>)}
        </div>
      )}
      <ErrorBox error={revertErr} />
      {saved && (savedInApp
        ? <div className="notice" style={{ marginBottom: 12 }}>{saved}.{saved !== 'Nothing changed' && ' Saved in the app and live in every environment; no pull request needed.'}</div>
        : <div className="notice" style={{ marginBottom: 12 }}>Saved to <span className="mono">{saved}</span>. Commit it from the Git page so it reaches the team.
          {reading?.state === 'on' && <div className="sub">dbt is reading the change…</div>}
          {reading?.state === 'done' && <div className="sub">dbt has read the change.</div>}
          {reading?.state === 'failed' && <div>dbt could not read the project{reading.error ? `: ${reading.error}` : ''}. The change is saved. {reading.run ? <Link to={`/p/${projectId}/runs/${reading.run}`}>See why</Link> : 'Run parse in Develop to try again.'}</div>}
          </div>)}
      {editing && canLabel && (
        <GovernanceEditor base={base} uid={uid} name={n.name} columns={n.columns} canCertify={can('admin')} isModel={n.resource_type === 'model'} isSource={n.resource_type === 'source'} gaps={row?.gaps ?? []}
          initial={{ owner: n.owner, team: n.team, domain: n.domain, certification: n.certification, deprecation_date: n.deprecation_date }}
          onCancel={() => setEditing(false)} onSaved={(f) => { setEditing(false); setSavedInApp(false); setSaved(f); readAgain() }} />
      )}
      {editingApp && (
        <GovernanceEditor base={base} uid={uid} name={n.name} columns={n.columns} canCertify mode="app" isModel={n.resource_type === 'model'} isSource={n.resource_type === 'source'} gaps={row?.gaps ?? []}
          initial={{ owner: n.owner, steward: n.steward, team: n.team, domain: n.domain, certification: n.certification, deprecation_date: n.deprecation_date }}
          onCancel={() => setEditingApp(false)} onSaved={(msg) => { setEditingApp(false); setSavedInApp(true); setSaved(msg); reloadGov(); reloadOverrides(); reload() }} />
      )}
      {!!mine.length && (
        <div className="notice" style={{ marginBottom: 12 }}>
          <b>Set in the app</b> (these win over the YAML until reverted):
          {mine.map((o) => (
            <div key={o.kind + o.key + o.field} className="row" style={{ gap: 8, marginTop: 4 }}>
              <span>{o.kind === 'column' ? `${o.label} sensitivity` : o.field.replace('_', ' ')} = <b>{o.value || 'none'}</b></span>
              <span className="sub">YAML says {o.yaml_value || 'nothing'} · {o.updated_by ?? 'someone'}, {new Date(o.updated_at).toLocaleString()}</span>
              {can('steward') && <button className="ghost" onClick={() => revert(o)}>Revert to YAML</button>}
            </div>
          ))}
        </div>
      )}
      {editingDocs && (
        <DescriptionEditor base={base} projectId={projectId!} uid={uid} name={n.name} columns={n.columns}
          onCancel={() => setEditingDocs(false)} onSaved={(f, d) => { setEditingDocs(false); setSavedInApp(false); setReading(null); setSaved(f); setShown(d) }} />
      )}
      <div className="node-grid">
        <div>
          <div className="tabs node-tabs" ref={tabsRef}>
            {tabs.map(([k, l]) => (
              <button key={k} className={tab === k ? 'on' : ''} onClick={() => { setTab(k); if (k === 'preview' && !preview) loadPreview() }}>{l}</button>
            ))}
          </div>
          {tab === 'lineage' && <Lineage embeddedUid={uid} />}
          {tab === 'health' && <EntityHealthPanel projectId={projectId!} uid={uid} />}
          {tab === 'profile' && <ProfilePanel projectId={projectId!} uid={uid} />}
          {tab === 'columns' && (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Column</th><th>Type</th><th>Sensitivity</th><th>Description</th><th>Tests</th><th>Comes from</th><th></th></tr></thead>
                <tbody>
                  {n.columns.map((c) => {
                    const ins = colLineage?.inputs.filter((e) => e.target_column === c.name.toLowerCase()) ?? []
                    return (
                      <tr key={c.name}>
                        <td className="mono"><b>{c.name}</b></td>
                        <td className="mono sub">{c.type ?? '–'}</td>
                        <td>
                          {(() => { const s = sens.get(c.name.toLowerCase()); return s ? <SensitivityBadge level={s.level} inherited={!s.declared} derived={s.derived} /> : <span className="sub">–</span> })()}
                        </td>
                        <td style={{ minWidth: 200 }}>{(shown?.columns[c.name] ?? c.description) ? <Markdown text={shown?.columns[c.name] ?? c.description} projectId={projectId} /> : <span className="sub">–</span>}</td>
                        <td>{c.tests.map((t) => <span key={t} className="badge" style={{ marginRight: 4 }}>{t}</span>)}</td>
                        <td style={{ fontSize: 12 }}>
                          {ins.map((e) => (
                            <div key={e.source + e.source_column}>
                              <Link to={link(e.source)} className="mono">{shortId(e.source)}.{e.source_column}</Link>{' '}
                              {e.transformation === 'transformed' && <span className="badge b-warn">transformed</span>}
                            </div>
                          ))}
                        </td>
                        <td>
                          <button className="ghost" onClick={() => navigate(`/p/${projectId}/lineage${qs({ focus: uid, column: c.name.toLowerCase() })}`)}>
                            Trace
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {colLineage?.warning && <div className="hint" style={{ padding: 10 }}>Column lineage: {colLineage.warning}</div>}
            </div>
          )}
          {tab === 'code' && (
            <div className="grid g2">
              <div><h3>Source</h3><pre className="code">{n.raw_code}</pre></div>
              <div><h3>Compiled</h3><pre className="code">{n.compiled_code ?? 'Not compiled yet. Run compile or build.'}</pre></div>
            </div>
          )}
          {tab === 'preview' && (
            preview === 'loading' ? <p className="sub">Querying the warehouse…</p>
              : typeof preview === 'string' ? <ErrorBox error={preview} />
              : preview && (
                <div className="table-wrap" style={{ maxHeight: 520 }}>
                  {!!preview.masked?.length && <div className="notice" style={{ margin: 8 }}>Values of {preview.masked.join(', ')} are masked: they are tagged sensitive and you do not have access to see them.</div>}
                  <table>
                    <thead><tr>{preview.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                    <tbody>
                      {preview.rows.map((r, i) => (
                        <tr key={i}>{preview.columns.map((c) => <td key={c} className="mono">{r[c] === null ? <span className="sub">null</span> : String(r[c])}</td>)}</tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )
          )}
          {tab === 'history' && (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Run</th><th>Status</th><th>Duration</th><th>Rows</th><th>Message</th><th>When</th></tr></thead>
                <tbody>
                  {n.history.map((h) => (
                    <tr key={h.run_id} className="click" onClick={() => navigate(`/p/${projectId}/runs/${h.run_id}`)}>
                      <td className="mono">#{h.run_id} {h.command}</td>
                      <td><Status value={h.status} /></td>
                      <td>{fmtSecs(h.execution_time)}</td>
                      <td>{h.rows_affected ?? '–'}</td>
                      <td style={{ maxWidth: 320 }}>{h.message}</td>
                      <td>{fmtTime(h.run_started_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {n.history.length === 0 && <div className="empty">No runs recorded for this node yet.</div>}
            </div>
          )}
          {tab === 'details' && (
            <div className="grid g2">
              <div><h3>Config</h3><pre className="code">{JSON.stringify(n.config, null, 2)}</pre></div>
              <div className="stack">
                {n.type_params && <div><h3>Metric definition</h3><pre className="code">{JSON.stringify({ type: n.metric_type, ...n.type_params }, null, 2)}</pre></div>}
                {n.measures && <div><h3>Semantic model</h3><pre className="code">{JSON.stringify({ model: n.model, entities: n.entities, dimensions: n.dimensions, measures: n.measures }, null, 2)}</pre></div>}
                {n.constraints && n.constraints.length > 0 && <div><h3>Constraints</h3><pre className="code">{JSON.stringify(n.constraints, null, 2)}</pre></div>}
                <div><h3>Meta</h3><pre className="code">{JSON.stringify(n.meta, null, 2)}</pre></div>
              </div>
            </div>
          )}
        </div>
        <div className="stack node-side">
          {n.health && n.health.status !== 'unknown' && (
            <div className={'panel ' + (n.health.upstream_only || n.health.status === 'warning' ? 'is-warn' : n.health.status === 'failing' ? 'is-bad' : 'is-ok')}>
              <h2>{n.health.upstream_only ? 'Reads from a failure' : n.health.status === 'failing' ? 'Failing' : n.health.status === 'warning' ? 'Has a warning' : 'Healthy'}</h2>
              {problems.length ? (
                <ul className="problems">
                  {problems.slice(0, 4).map((p, i) => <li key={i}><b>{p.label}</b>{p.unique_id ? <Link to={healthTarget(projectId!, { unique_id: p.unique_id, resource_type: p.resource_type ?? '' })}>{p.text}</Link> : p.text}</li>)}
                  {problems.length > 4 && <li>and {problems.length - 4} more</li>}
                </ul>
              ) : <p>{n.health.reason || 'Everything that is checked passes.'}</p>}
              {n.health.status !== 'healthy' && <button onClick={seeChecks}>See the checks</button>}
            </div>
          )}
          <div className="panel flow-list">
            <h2>Directly upstream ({n.parents.length})</h2>
            {n.parents.map((p) => <Link key={p} className="mono" to={link(p)}>{shortId(p)}</Link>)}
            <span className="mono here">{n.label ?? n.name}</span>
            <h2>Directly downstream ({children.length})</h2>
            {children.map((c) => <Link key={c} className="mono" to={link(c)}>{shortId(c)}</Link>)}
          </div>
          <div className="panel">
            <h2>About</h2>
            <dl className="kv">
              <dt>Owner</dt><dd>{n.owner ?? n.group_owner?.name ?? <span className="badge b-warn">none</span>}</dd>
              {['model', 'source'].includes(n.resource_type) && (<><dt>Team</dt><dd>{n.team ?? '–'}</dd><dt>Domain</dt><dd>{n.domain ? <DomainLink projectId={projectId} name={n.domain} plain /> : '–'}</dd></>)}
              {n.resource_type === 'model' && (<><dt>Status</dt><dd><CertBadge value={n.certification} /></dd></>)}
              {n.group_owner?.email && (<><dt>Contact</dt><dd>{n.group_owner.email}</dd></>)}
              <dt>Package</dt><dd>{n.package_name}</dd>
              <dt>File</dt><dd className="mono" style={{ fontSize: 12 }}>{n.path ?? '–'}</dd>
              {n.row_count != null && (<><dt>Rows</dt><dd>{n.row_count}</dd></>)}
              {n.version != null && (<><dt>Version</dt><dd>v{String(n.version)} (latest v{String(n.latest_version)})</dd></>)}
              {n.deprecation_date && (<><dt>Deprecated</dt><dd>{n.deprecation_date}</dd></>)}
              {n.history[0] && (<><dt>Last run</dt><dd><Status value={n.history[0].status} /> {fmtTime(n.history[0].run_started_at)}</dd></>)}
            </dl>
          </div>
          {!!n.glossary?.length && (
            <div className="panel">
              <h2>Business terms</h2>
              {n.glossary.map((t) => (
                <div key={t.id} style={{ marginBottom: 8 }}>
                  <Link to={`/p/${projectId}/glossary?term=${t.id}`}><b>{t.name}</b></Link>
                  {t.status !== 'approved' && <span className="badge" style={{ marginLeft: 6 }}>{t.status}</span>}
                  {t.columns.length > 0 && <span className="hint mono"> · {t.columns.join(', ')}</span>}
                  <div className="hint">{t.definition}</div>
                </div>
              ))}
            </div>
          )}
          <div className="panel">
            <h2>Tests ({n.tests.length})</h2>
            {n.tests.map((t) => <div key={t.unique_id} className="mono" style={{ fontSize: 12 }}>{t.name}</div>)}
          </div>
        </div>
      </div>
    </>
  )
}
