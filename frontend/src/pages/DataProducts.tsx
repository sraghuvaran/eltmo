import type { BusinessTerm } from '../components/Terms'
import Icon from '../components/Icon'
import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../components/auth'
import Combobox from '../components/Combobox'
import type { Connections } from '../components/ProductConnections'
import ProductDraft, { type ProductTexts } from '../components/ProductDraft'
import { Empty, ErrorBox, useApi, Loading } from '../components/common'
import { plainText } from '../components/Markdown'
import { EditNotice, useFileEditing } from '../components/editing'
import { opts, ownerOptions, usePickLists } from '../components/pickLists'
import { ActionBar } from '../components/ui'

export interface ProductMember { unique_id: string; name: string; type: string; certification: string; owner: string | null; tests: number; documented: boolean; access: string | null; deprecated: boolean; description: string; built_at?: string | null; health?: { status: string; reason?: string; upstream_only?: boolean } | null }
export interface ProductRow {
  name: string; file: string; error: string | null; title: string; description: string | null; audience?: string | null; questions?: string[]; limits?: string | null; domain: string | null
  owner: string | null; steward?: string | null; team: string | null; status: string; contract_name: string | null; model_refs: string[]
  targets: Record<string, unknown>; links: { title: string; url: string }[]
  members: ProductMember[]; member_ids: string[]; missing: string[]
  contract: { name: string; found: boolean; status: string | null; version: string | null; health: string | null; consumers: string[] } | null
  readers: { unique_id: string; name: string; type: string; via: string; url?: string }[]
  usage: { queries: number; users: string[]; days?: number }
  checklist: { key: string; label: string; ok: boolean }[]; ready: boolean
  yaml?: string; metrics?: { name: string; label: string; description: string; how: string }[]; terms?: BusinessTerm[]; connections?: Connections | null
}
interface Overview { environment: string; products: ProductRow[]; has_manifest: boolean; counts: { products: number; active: number; models_in_products: number }; domains: string[] }

export const ProductStatus = ({ value }: { value: string }) => (
  <span className={`badge ${value === 'active' ? 'b-ok' : value === 'deprecated' ? 'b-warn' : ''}`}>{value}</span>
)

export function ProductForm({ projectId, initial, onDone, onCancel }: { projectId: string; initial: ProductRow | null; onDone: (name: string) => void; onCancel: () => void }) {
  const base = `/api/projects/${projectId}`
  const { data: catalog } = useApi<{ nodes: { unique_id: string; name: string; resource_type: string; from_package?: boolean }[] }>(`${base}/catalog`)
  const { data: contracts } = useApi<{ contracts: { name: string }[] }>(`${base}/contracts`)
  const picks = usePickLists(projectId)
  const [name, setName] = useState(initial?.name ?? '')
  const [title, setTitle] = useState(initial?.title && initial.title !== initial.name ? initial.title : '')
  const [description, setDescription] = useState(initial?.description ?? '')
  const [audience, setAudience] = useState(initial?.audience ?? '')
  const [questions, setQuestions] = useState((initial?.questions ?? []).join('\n')) // one on each line
  const [limits, setLimits] = useState(initial?.limits ?? '')
  const [links, setLinks] = useState(initial?.links ?? [])
  const [domain, setDomain] = useState(initial?.domain ?? '')
  const [owner, setOwner] = useState(initial?.owner ?? '')
  const [team, setTeam] = useState(initial?.team ?? '')
  const [status, setStatus] = useState(initial?.status ?? 'draft')
  const [models, setModels] = useState<string[]>(initial?.model_refs ?? [])
  const [contract, setContract] = useState(initial?.contract_name ?? '')
  const [err, setErr] = useState<string | null>(null)
  const [problems, setProblems] = useState<string[]>([])
  const nodes = (catalog?.nodes ?? []).filter((n) => ['model', 'seed', 'snapshot'].includes(n.resource_type) && !n.from_package)
  const asked = questions.split('\n').map((q) => q.trim()).filter(Boolean)
  const setLink = (i: number, next: Partial<{ title: string; url: string }>) => setLinks(links.map((l, k) => (k === i ? { ...l, ...next } : l)))
  const take = (next: Partial<ProductTexts>) => {
    if (next.name !== undefined) setName(next.name)
    if (next.title !== undefined) setTitle(next.title)
    if (next.description !== undefined) setDescription(next.description)
    if (next.audience !== undefined) setAudience(next.audience)
    if (next.questions !== undefined) setQuestions(next.questions.join('\n'))
    if (next.limits !== undefined) setLimits(next.limits)
    if (next.domain !== undefined) setDomain(next.domain)
    if (next.models !== undefined) setModels(next.models)
  }
  const save = async () => {
    setErr(null)
    const body = { name: name.trim(), title: title.trim() || null, description: description.trim() || null, audience: audience.trim() || null, questions: asked, limits: limits.trim() || null, domain: domain.trim() || null, owner: owner.trim() || null,
      team: team.trim() || null, status, models, contract: contract || null, targets: initial?.targets && Object.keys(initial.targets).length ? initial.targets : null, links: links.filter((l) => l.url.trim()) }
    try {
      const r = initial
        ? await api.put<{ name: string; problems: string[] }>(`${base}/products/${encodeURIComponent(initial.name)}`, body)
        : await api.post<{ name: string; problems: string[] }>(`${base}/products`, body)
      if (r.problems.length) { setProblems(r.problems); return }
      onDone(r.name)
    } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <h2>{initial ? `Edit ${initial.name}` : 'New data product'}</h2>
      <p className="hint">A data product is a group of models one team publishes together. It is saved as <span className="mono">products/{name || 'name'}.yml</span> in your workspace; commit it from the Git page.</p>
      <ProductDraft projectId={projectId} editing={initial?.name ?? null} now={{ name, title, description, audience, questions: asked, limits, domain, models }} onChange={take} />
      <ErrorBox error={err} />
      {problems.length > 0 && (
        <div className="notice" style={{ marginBottom: 8 }}>
          <b>Saved, with things to fix:</b>
          <ul style={{ margin: '4px 0 0', paddingLeft: 18 }}>{problems.map((p) => <li key={p}>{p}</li>)}</ul>
          <button style={{ marginTop: 6 }} onClick={() => onDone(name.trim())}>Continue</button>
        </div>
      )}
      <div className="grid g3">
        <label>Name<input value={name} onChange={(e) => setName(e.target.value)} placeholder="customer_360" /></label>
        <label>Title<input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Customer 360" /></label>
        <label>Status
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="draft">Draft</option><option value="active">Active</option><option value="deprecated">Deprecated</option>
          </select>
        </label>
      </div>
      <label style={{ display: 'block', marginTop: 10 }}>Description<textarea rows={3} style={{ width: '100%' }} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="What it is for and who should use it" /></label>
      <label style={{ display: 'block', marginTop: 10 }}>Who it is for<input style={{ display: 'block', width: '100%' }} value={audience} onChange={(e) => setAudience(e.target.value)} placeholder="Marketing and customer success" /></label>
      <div className="grid g2" style={{ marginTop: 10 }}>
        <label>Questions it answers, one on each line<textarea rows={4} style={{ width: '100%' }} value={questions} onChange={(e) => setQuestions(e.target.value)} placeholder={'Which customers buy most?\nWhere do new customers come from?'} /></label>
        <label>Known limits<textarea rows={4} style={{ width: '100%' }} value={limits} onChange={(e) => setLimits(e.target.value)} placeholder="What to know before using it, like: guest checkouts are not included" /></label>
      </div>
      <p className="hint">The description and the known limits can use markdown. What its metrics mean, how fresh the data is and who uses it are shown on the page by themselves.</p>
      <div className="grid g3" style={{ marginTop: 10 }}>
        <label>Owner<Combobox freeText whole ariaLabel="Owner" value={owner} onChange={setOwner} options={ownerOptions(picks)} placeholder="Pick a person or type an email" /></label>
        <label>Team<Combobox freeText whole ariaLabel="Team" value={team} onChange={setTeam} options={opts(picks?.teams)} placeholder="Pick or type a team" /></label>
        <label>Domain<Combobox freeText whole ariaLabel="Domain" value={domain} onChange={setDomain} options={opts(picks?.domains)} placeholder="Pick or type a domain" /></label>
      </div>
      <div className="grid g2" style={{ marginTop: 10 }}>
        <label>Models in this product
          <Combobox multiple ariaLabel="Models" value={models} onChange={setModels} placeholder="Search models…"
            options={nodes.map((n) => ({ value: n.name, label: n.name, hint: n.resource_type }))} />
        </label>
        <label>Data contract (optional)
          <Combobox ariaLabel="Data contract" value={contract} onChange={setContract} placeholder="No contract"
            options={[{ value: '', label: 'No contract' }, ...(contracts?.contracts ?? []).map((c) => ({ value: c.name, label: c.name }))]} />
        </label>
      </div>
      <div role="group" aria-label="Links" style={{ marginTop: 10 }}>
        {links.length > 0 && <p className="sub" style={{ margin: '0 0 6px' }}>Links</p>}
        {links.map((l, i) => (
          <div key={i} className="product-link">
            <input aria-label={`Name of link ${i + 1}`} value={l.title} onChange={(e) => setLink(i, { title: e.target.value })} placeholder="Runbook" />
            <input aria-label={`Address of link ${i + 1}`} type="url" value={l.url} onChange={(e) => setLink(i, { url: e.target.value })} placeholder="https://" />
            <button type="button" className="ghost sm" aria-label={`Remove link ${i + 1}`} onClick={() => setLinks(links.filter((_, k) => k !== i))}><Icon name="x" size={13} /></button>
          </div>
        ))}
        <button type="button" className="sm" onClick={() => setLinks([...links, { title: '', url: '' }])}><Icon name="plus" size={13} />Add a link</button>
      </div>
      <div className="row" style={{ justifyContent: 'flex-end', marginTop: 12 }}>
        <button onClick={onCancel}>Cancel</button>
        <button className="primary" disabled={!name.trim() || !models.length} onClick={save}>{initial ? 'Save changes' : 'Create data product'}</button>
      </div>
    </div>
  )
}

export default function DataProducts() {
  const { projectId = '' } = useParams()
  const { can } = useSession()
  const { canEdit, reason } = useFileEditing()
  const { data, error, reload, loading } = useApi<Overview>(`/api/projects/${projectId}/products`)
  const [creating, setCreating] = useState(false)
  const [domain, setDomain] = useState('')
  const [filter, setFilter] = useState('')
  const rows = (data?.products ?? []).filter((p) => (!domain || p.domain === domain)
    && (!filter || [p.name, p.title, p.owner, p.team, p.domain].some((x) => (x ?? '').toLowerCase().includes(filter.toLowerCase()))))
  const base = `/p/${projectId}`
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Data products</h1>
          <p className="sub">Models a team publishes together, with an owner, a domain, an optional contract and quality targets. Each is a YAML file in <span className="mono">products/</span>.</p>
        </div>
        <ActionBar>
          {can('developer') && canEdit && <button className="primary" onClick={() => setCreating(true)}><Icon name="plus" size={14} /> New data product</button>}
        </ActionBar>
      </div>
      <EditNotice reason={can('developer') ? reason : null} />
      <ErrorBox error={error} />
      {!data && !error && <Loading />}
      {creating && <ProductForm projectId={projectId} initial={null} onCancel={() => setCreating(false)} onDone={() => { setCreating(false); reload() }} />}
      {data && (
        <div className="grid g3" style={{ marginBottom: 16 }}>
          <div className="panel stat"><div className="v">{data.counts.products}</div><div className="l">Data products</div></div>
          <div className="panel stat"><div className="v">{data.counts.active}</div><div className="l">Active</div></div>
          <div className="panel stat"><div className="v">{data.counts.models_in_products}</div><div className="l">Models in a product</div></div>
        </div>
      )}
      {data && data.products.length > 0 && (
        <div className="row" style={{ marginBottom: 12 }}>
          <input style={{ maxWidth: 320 }} placeholder="Filter by name, owner, team or domain" value={filter} onChange={(e) => setFilter(e.target.value)} />
          <select value={domain} onChange={(e) => setDomain(e.target.value)}>
            <option value="">All domains</option>
            {data.domains.map((d) => <option key={d} value={d}>{d}</option>)}
          </select>
        </div>
      )}
      {data && (rows.length ? (
        <div className="table-wrap">
          <table>
            <thead><tr><th>Data product</th><th>Status</th><th>Domain</th><th>Owner</th><th>Models</th><th>Contract</th><th>Used by ({'30 days'})</th><th>Ready</th></tr></thead>
            <tbody>
              {rows.map((p) => p.error ? (
                <tr key={p.file}><td><span className="mono">{p.file}</span></td><td colSpan={7} style={{ color: 'var(--bad)' }}>{p.error}</td></tr>
              ) : (
                <tr key={p.name}>
                  <td><Link to={`${base}/products/${encodeURIComponent(p.name)}`}><b>{p.title}</b></Link>{p.title !== p.name && <span className="sub mono"> {p.name}</span>}
                    {p.description && <div className="hint">{plainText(p.description, 110)}</div>}</td>
                  <td><ProductStatus value={p.status} /></td>
                  <td>{p.domain ?? <span className="sub">none</span>}</td>
                  <td>{p.owner ?? <span className="sub">no owner</span>}{p.team && <div className="hint">{p.team}</div>}</td>
                  <td>{p.members.length}{p.missing.length > 0 && <span className="badge b-bad" style={{ marginLeft: 6 }}>{p.missing.length} missing</span>}</td>
                  <td>{p.contract ? <Link to={`${base}/contracts/${encodeURIComponent(p.contract.name)}`}>{p.contract.name}</Link> : <span className="sub">none</span>}</td>
                  <td>{p.usage.queries} queries · {p.usage.users.length} people<div className="hint">{p.readers.length} downstream</div></td>
                  <td>{p.checklist.filter((c) => c.ok).length}/{p.checklist.length}{p.ready && <span className="badge b-ok" style={{ marginLeft: 6 }}>ready</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : !loading && <Empty>{data.products.length ? 'No data product matches.' : <>No data products yet. Group the models a team stands behind, such as the ones behind one dashboard or one domain.{!data.has_manifest && ' Build the project first so models can be found.'}</>}</Empty>)}
    </>
  )
}
