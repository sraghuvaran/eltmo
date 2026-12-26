import { useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, qs, type Column } from '../api'
import { useAi } from '../components/ai'
import { useSession } from '../components/auth'
import { CertBadge, Empty, ErrorBox, HealthBadge, Pending, fmtTime, useApi } from '../components/common'
import DescriptionEditor from '../components/DescriptionEditor'
import Icon from '../components/Icon'
import Markdown, { plainText } from '../components/Markdown'
import ProductAsk from '../components/ProductAsk'
import ProductConnections from '../components/ProductConnections'
import { DomainLink, TermList } from '../components/Terms'
import { safeUrl } from '../components/safeUrl'
import { ago } from '../components/SyncHealth'
import { EditNotice, useFileEditing } from '../components/editing'
import { ActionBar } from '../components/ui'
import { CheckStatus, ContractStatus } from './Contracts'
import { ProductStewardPanel } from '../components/Stewardship'
import { ProductForm, ProductStatus, type ProductRow } from './DataProducts'

/** The documentation of one of its models: the same editor as in the Catalog, with a draft already on its way. */
function ModelDocs({ projectId, uid, name, onSaved, onCancel }: { projectId: string; uid: string; name: string; onSaved: (file: string) => void; onCancel: () => void }) {
  const base = `/api/projects/${projectId}`
  const { data, error } = useApi<{ columns: Column[] }>(`${base}/catalog/node${qs({ uid })}`)
  if (!data) return <Pending error={error} />
  return <DescriptionEditor base={base} projectId={projectId} uid={uid} name={name} columns={data.columns} draftNow onSaved={onSaved} onCancel={onCancel} />
}

const minutes = (at: string) => Math.max(0, (Date.now() - new Date(at).getTime()) / 60_000)
const Built = ({ at }: { at?: string | null }) => (at ? <span title={fmtTime(at)}>{ago(minutes(at))}</span> : <span className="sub">not yet</span>)
const RANK = ['healthy', 'unknown', 'warning', 'failing']

export default function DataProductPage() {
  const { projectId = '', name = '' } = useParams()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { can } = useSession()
  const { canEdit, reason } = useFileEditing()
  const base = `/api/projects/${projectId}`
  const { data: p, error, reload } = useApi<ProductRow>(`${base}/products/${encodeURIComponent(name)}`)
  const [editing, setEditing] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const ai = useAi(projectId)
  const [docsFor, setDocsFor] = useState<string | null>(null)
  const [written, setWritten] = useState<Record<string, string>>({}) // model -> the file its new texts are in
  if (error && !p) return <ErrorBox error={error} />
  if (!p) return <Pending error={error} />
  const link = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  const remove = async () => {
    if (!window.confirm(`Delete the data product ${p.name}? Its file is removed from your workspace; the models are untouched. Commit the deletion from the Git page.`)) return
    try { await api.del(`${base}/products/${encodeURIComponent(p.name)}`); navigate(`/p/${projectId}/products`) } catch (e) { setErr((e as Error).message) }
  }
  const technical = params.get('view') === 'technical'
  const unwritten = [!p.description && 'what it is for', !p.audience && 'who it is for', !p.questions?.length && 'questions it answers', !p.limits && 'known limits'].filter(Boolean)
  const built = p.members.map((m) => m.built_at)
  const oldest = built.length && built.every(Boolean) ? [...built].sort()[0] : null // as fresh as its oldest table
  const worst = p.members.map((m) => m.health).filter((h) => !!h).sort((a, b) => RANK.indexOf(b.status) - RANK.indexOf(a.status))[0]
  const targets = Object.entries(p.targets ?? {})
  return (
    <>
      <div className="page-head">
        <div>
          <div className="row" style={{ marginBottom: 6 }}>
            <ProductStatus value={p.status} />{p.domain && <DomainLink projectId={projectId} name={p.domain} />}
            {p.ready && <span className="badge b-ok">ready</span>}
          </div>
          <h1>{p.title}</h1>
          <div className="sub">{p.owner ?? 'No owner'}{p.steward ? ` · steward ${p.steward}` : ''}{p.team ? ` · ${p.team}` : ''} · <span className="mono">{p.file}</span></div>
        </div>
        <ActionBar>
          <Link to={`/p/${projectId}/products`}><button>All data products</button></Link>
          {can('developer') && canEdit && <button onClick={() => setEditing(true)}>Edit</button>}
          {can('developer') && canEdit && <button className="ghost danger" onClick={remove}>Delete</button>}
        </ActionBar>
      </div>
      <EditNotice reason={can('developer') ? reason : null} />
      <ErrorBox error={err} />
      {editing && <ProductForm projectId={projectId} initial={p} onCancel={() => setEditing(false)} onDone={(n) => { setEditing(false); if (n !== p.name) navigate(`/p/${projectId}/products/${encodeURIComponent(n)}`, { replace: true }); else reload() }} />}
      {can('steward') && <ProductStewardPanel key={`${p.status}${p.owner}${p.steward}${p.team}${p.domain}`} projectId={projectId} name={p.name} initial={p} onSaved={reload} />}
      <div className="tabs" role="group" aria-label="What to show">
        <button className={technical ? '' : 'on'} aria-pressed={!technical} onClick={() => setParams({}, { replace: true })}>Business</button>
        <button className={technical ? 'on' : ''} aria-pressed={technical} onClick={() => setParams({ view: 'technical' }, { replace: true })}>Technical</button>
      </div>
      {!technical && <>
      <section className="panel product-about" aria-label="About this product" style={{ marginBottom: 16 }}>
        <h2>What it is for</h2>
        {p.description ? <Markdown text={p.description} projectId={projectId} /> : <p className="sub">Nobody has described this product yet.</p>}
        {p.audience && <><h3>Who it is for</h3><p>{p.audience}</p></>}
        {!!p.questions?.length && <><h3>Questions it answers</h3><ul>{p.questions.map((q) => <li key={q}>{q}</li>)}</ul></>}
        {p.limits && <><h3>Known limits</h3><Markdown text={p.limits} projectId={projectId} /></>}
        {p.links.length > 0 && <><h3>Links</h3><div className="row">{p.links.map((l) => <a key={l.url} href={safeUrl(l.url)} target="_blank" rel="noreferrer noopener">{l.title}</a>)}</div></>}
        {can('developer') && canEdit && !editing && unwritten.length > 0 && <p className="hint">Not written yet: {unwritten.join(', ')}. <button type="button" className="link" onClick={() => setEditing(true)}>Write it</button></p>}
      </section>
      <div className="grid g3" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{oldest ? ago(minutes(oldest)) : 'Not yet'}</div><div className="l">Last refreshed{worst && <> · <HealthBadge value={worst} /></>}</div></div>
        <div className="panel stat"><div className="v">{p.usage.queries}</div><div className="l">Queries in {p.usage.days ?? 30} days by {p.usage.users.length} {p.usage.users.length === 1 ? 'person' : 'people'}</div></div>
        <div className="panel stat"><div className="v">{p.readers.length}</div><div className="l">Downstream models and dashboards</div></div>
      </div>
      <ProductAsk key={p.name} projectId={projectId} name={p.name} metrics={p.metrics ?? []} questions={p.questions} />
      {!!p.metrics?.length && (
        <section className="panel" aria-label="What its metrics mean" style={{ marginBottom: 16 }}>
          <h2>What its metrics mean</h2>
          <div className="table-wrap"><table>
            <thead><tr><th>Metric</th><th>Meaning</th><th></th></tr></thead>
            <tbody>{p.metrics.map((x) => (
              <tr key={x.name}><td><b>{x.label}</b></td><td>{plainText(x.description, 300)}{x.how ? <div className="sub">{x.how}</div> : !x.description && <span className="sub">Not described yet</span>}</td>
                <td><Link aria-label={`Explore ${x.label}`} to={`/p/${projectId}/metrics${qs({ q: JSON.stringify({ values: [x.name] }) })}`}>Explore</Link></td></tr>
            ))}</tbody>
          </table></div>
        </section>
      )}
      {!!p.terms?.length && (
        <section className="panel" aria-label="Words it uses" style={{ marginBottom: 16 }}>
          <h2>Words it uses</h2>
          <TermList projectId={projectId} terms={p.terms} />
        </section>
      )}
      <div className="grid g2" style={{ marginBottom: 16, alignItems: 'start' }}>
        <div className="panel">
          <h2>What is in it</h2>
          {p.missing.length > 0 && <div className="error" style={{ marginBottom: 8 }}>Not found in the project: {p.missing.join(', ')}</div>}
          <ul className="product-in">{p.members.map((m) => <li key={m.unique_id}><Link to={link(m.unique_id)}><b>{m.name}</b></Link><div className="sub">{plainText(m.description, 200) || 'Not described yet'}</div></li>)}</ul>
        </div>
        <div className="panel">
          <h2>Who relies on it</h2>
          {p.readers.length ? (
            <div className="table-wrap"><table>
              <thead><tr><th>Reader</th><th>Type</th><th>Reads</th></tr></thead>
              <tbody>{p.readers.map((r) => (
                <tr key={r.unique_id}><td>{r.type === 'bi_dashboard' ? (r.url ? <a href={r.url} target="_blank" rel="noreferrer noopener">{r.name}</a> : r.name) : <Link to={r.type === 'report' && r.url ? r.url : link(r.unique_id)}>{r.name}</Link>}</td><td><span className="badge">{r.type.replace('_', ' ')}</span></td><td className="sub">{r.via}</td></tr>
              ))}</tbody>
            </table></div>
          ) : <Empty>Nothing outside this product reads it.</Empty>}
          {p.usage.users.length > 0 && <p className="hint">Queried by {p.usage.users.slice(0, 8).join(', ')}{p.usage.users.length > 8 ? '…' : ''}.</p>}
        </div>
      </div>
      </>}
      {technical && <>
      <div className="panel" style={{ marginBottom: 16 }}>
        <h2>Models</h2>
        {p.missing.length > 0 && <div className="error" style={{ marginBottom: 8 }}>Not found in the project: {p.missing.join(', ')}</div>}
        {docsFor && <ModelDocs key={docsFor} projectId={projectId} uid={docsFor} name={p.members.find((m) => m.unique_id === docsFor)?.name ?? docsFor} onCancel={() => setDocsFor(null)} onSaved={(file) => { setWritten((w) => ({ ...w, [docsFor]: file })); setDocsFor(null) }} />}
        {Object.keys(written).length > 0 && <div className="notice" style={{ marginBottom: 8 }}>Saved to <span className="mono">{[...new Set(Object.values(written))].join(', ')}</span>. It shows here after the next build. Commit it from the Git page so it reaches the team.</div>}
        <div className="table-wrap"><table>
          <thead><tr><th>Model</th><th>One row per</th><th>Health</th><th>Last built</th><th>Certification</th><th>Owner</th><th>Access</th><th>Tests</th><th>Documented</th></tr></thead>
          <tbody>{p.members.map((m) => (
            <tr key={m.unique_id}>
              <td><Link to={link(m.unique_id)}><b>{m.name}</b></Link> <span className="sub">{m.type}</span> · <Link className="sub" to={`/p/${projectId}/lineage${qs({ focus: m.unique_id })}`}>Lineage</Link></td>
              <td>{p.connections?.keys[m.unique_id]?.length ? <span className="mono">{p.connections.keys[m.unique_id].join(' + ')}</span> : <span className="sub">not known</span>}</td>
              <td>{m.health ? <HealthBadge value={m.health} /> : <span className="sub">not known</span>}</td>
              <td><Built at={m.built_at} /></td>
              <td><CertBadge value={m.certification} /></td>
              <td>{m.owner ?? <span className="sub">none</span>}</td>
              <td>{m.access ?? <span className="sub">protected</span>}</td>
              <td>{m.tests || <span className="badge b-warn">none</span>}</td>
              <td>{m.documented ? 'yes' : written[m.unique_id] ? <span className="badge b-ok">written</span> : <div className="row" style={{ gap: 8 }}><span className="badge b-warn">no</span>{ai?.features.docs && can('developer') && canEdit && <button className="sm" disabled={!!docsFor} aria-label={`Draft docs for ${m.name}`} onClick={() => setDocsFor(m.unique_id)}><Icon name="sparkle" size={13} />Draft docs</button>}</div>}</td>
            </tr>
          ))}</tbody>
        </table></div>
      </div>
      {p.connections && <ProductConnections projectId={projectId} name={p.name} connections={p.connections} canEdit={can('developer') && canEdit} nodeLink={link} onSaved={reload} />}
      <div className="grid g2" style={{ marginBottom: 16, alignItems: 'start' }}>
        <div className="panel">
          <h2>Readiness</h2>
          <ul className="stack" style={{ margin: 0, paddingLeft: 0, listStyle: 'none' }}>
            {p.checklist.map((c) => <li key={c.key}><span className={`badge ${c.ok ? 'b-ok' : 'b-warn'}`}>{c.ok ? 'yes' : 'not yet'}</span> {c.label}</li>)}
          </ul>
        </div>
        <div className="panel">
          <h2>Data contract</h2>
          {p.contract ? (p.contract.found ? (
            <div className="row">
              <Link to={`/p/${projectId}/contracts/${encodeURIComponent(p.contract.name)}`}><b>{p.contract.name}</b></Link> <span className="sub">v{p.contract.version}</span>
              {p.contract.status && <ContractStatus value={p.contract.status} />}<CheckStatus value={p.contract.health} />
              <span className="sub">{p.contract.consumers.length} consumers</span>
            </div>
          ) : <span className="sub">The contract {p.contract.name} named in the file does not exist.</span>) : <span className="sub">No contract. Add one from the Data contracts page, then name it here.</span>}
          <h2 style={{ marginTop: 16 }}>Quality targets</h2>
          {targets.length ? (
            <table><tbody>{targets.map(([k, v]) => <tr key={k}><td className="mono">{k}</td><td>{typeof v === 'object' ? JSON.stringify(v) : String(v)}</td></tr>)}</tbody></table>
          ) : <span className="sub">None set. Targets live under <span className="mono">targets:</span> in the product file.</span>}
        </div>
      </div>
      </>}
    </>
  )
}
