import { Link, useParams } from 'react-router-dom'
import { useSession } from '../components/auth'
import { CertBadge, Empty, ErrorBox, Loading, Pending, useApi } from '../components/common'
import { plainText } from '../components/Markdown'
import { DomainLink } from '../components/Terms'
import { ActionBar } from '../components/ui'
import { CheckStatus, ContractStatus } from './Contracts'
import { ProductStatus } from './DataProducts'

interface Counts { name: string; models: number; sources: number; products: number; terms: number; contracts: number; certified: number; problems: number; failing: number; sensitive: number }
interface Through { domain: string; through: { from: string; from_id: string; to: string; to_id: string }[] }
interface Detail {
  name: string; counts: Counts; teams: string[]
  models: { unique_id: string; name: string; owner: string | null; certification: string; readers: number; tests: number; sensitive: number; issues: { text: string }[] }[]
  sources: { unique_id: string; name: string; owner: string | null }[]
  products: { name: string; title: string; status: string; owner: string | null; ready: boolean; models: number; readers: number; description: string | null }[]
  terms: { id: number; name: string; definition: string; status: string }[]
  contracts: { name: string; status: string; version: string; health: string | null; consumers: number }[]
  people: { name: string; owns: number; looks_after: number; steward: boolean }[]
  problems: { kind: string; id: string; name: string; level: 'bad' | 'warn'; text: string }[]
  reads: Through[]; feeds: Through[]
}

/** The domains of the project with what each holds, on the Governance page. */
export function DomainsPanel({ projectId }: { projectId: string }) {
  const { data, error } = useApi<Counts[]>(`/api/projects/${projectId}/governance/domains`)
  return (
    <section className="panel" style={{ marginBottom: 16 }} aria-label="Domains">
      <h2>Domains</h2>
      <p className="hint">Open one to see its products, models, terms, contracts, people and what needs work.</p>
      <ErrorBox error={error} />
      {!data && !error && <Loading />}
      {data && !data.length && <Empty>No domain yet. Give a model, data product or glossary term a domain, and it shows here.</Empty>}
      {!!data?.length && (
        <div className="table-wrap"><table>
          <thead><tr><th>Domain</th><th>Products</th><th>Models</th><th>Certified</th><th>Terms</th><th>Contracts</th><th>To fix</th></tr></thead>
          <tbody>{data.map((d) => (
            <tr key={d.name}><td><b><DomainLink projectId={projectId} name={d.name} plain /></b></td><td>{d.products}</td><td>{d.models}</td><td>{d.models ? `${d.certified} of ${d.models}` : '–'}</td><td>{d.terms}</td><td>{d.contracts}</td>
              <td>{d.failing > 0 && <span className="badge b-bad">{d.failing} broken</span>} {d.problems - d.failing > 0 && <span className="badge b-warn">{d.problems - d.failing}</span>}{!d.problems && <span className="badge b-ok">nothing</span>}</td></tr>
          ))}</tbody>
        </table></div>
      )}
    </section>
  )
}

function Way({ projectId, title, none, items }: { projectId: string; title: string; none: string; items: Through[] }) {
  const node = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  return (
    <div>
      <h3>{title}</h3>
      {items.length ? items.map((x) => (
        <details key={x.domain}><summary><DomainLink projectId={projectId} name={x.domain} plain /> <span className="sub">{x.through.length} {x.through.length === 1 ? 'connection' : 'connections'}</span></summary>
          <ul>{x.through.map((t) => <li key={t.from_id + t.to_id}><Link to={node(t.from_id)}>{t.from}</Link> <span className="sub">is read by</span> <Link to={node(t.to_id)}>{t.to}</Link></li>)}</ul>
        </details>
      )) : <span className="sub">{none}</span>}
    </div>
  )
}

export default function Domain() {
  const { projectId = '', name = '' } = useParams()
  const { data: d, error } = useApi<Detail>(`/api/projects/${projectId}/governance/domains/${encodeURIComponent(name)}`)
  const { can } = useSession()
  if (error && !d) return <><p><Link to={`/p/${projectId}/governance`}>← Governance</Link></p><ErrorBox error={error} /></>
  if (!d) return <Pending error={error} />
  const node = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  const to = (p: Detail['problems'][number]) => ({ model: node(p.id), contract: `/p/${projectId}/contracts/${encodeURIComponent(p.id)}`, product: `/p/${projectId}/products/${encodeURIComponent(p.id)}`, term: `/p/${projectId}/glossary?term=${p.id}` })[p.kind] ?? '#'
  const c = d.counts
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{d.name}</h1>
          <div className="sub">Business domain{d.teams.length ? ` · ${d.teams.join(', ')}` : ''}</div>
        </div>
        <ActionBar><Link className="btn" to={`/p/${projectId}/governance`}>Governance</Link></ActionBar>
      </div>
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{c.products}</div><div className="l">Data products</div></div>
        <div className="panel stat"><div className="v">{c.certified} / {c.models}</div><div className="l">Models certified</div></div>
        <div className="panel stat"><div className="v">{c.sensitive}</div><div className="l">Models with sensitive data</div></div>
        <div className="panel stat"><div className="v">{c.problems}</div><div className="l">To fix{c.failing ? `, ${c.failing} broken` : ''}</div></div>
      </div>
      <div className="grid g2" style={{ marginBottom: 16, alignItems: 'start' }}>
        <section className="panel" aria-label="What needs work">
          <h2>What needs work</h2>
          {d.problems.length ? (
            <div className="table-wrap" style={{ maxHeight: 340 }}><table><tbody>
              {d.problems.map((p, i) => <tr key={i}><td><Link to={to(p)}>{p.name}</Link></td><td>{p.level === 'bad' && <span className="badge b-bad">broken</span>} {p.text}</td></tr>)}
            </tbody></table></div>
          ) : <Empty>Nothing. Everything here passes the rules.</Empty>}
        </section>
        <section className="panel domain-ways" aria-label="How it connects">
          <h2>How it connects</h2>
          <Way projectId={projectId} title="Reads from" none="No other domain." items={d.reads} />
          <Way projectId={projectId} title="Feeds" none="No other domain." items={d.feeds} />
          <h3>People</h3>
          {d.people.length ? <ul>{d.people.map((p) => <li key={p.name}>{p.name} <span className="sub">{[p.steward && 'data steward', p.owns > 0 && `owns ${p.owns}`, p.looks_after > 0 && `looks after ${p.looks_after}`].filter(Boolean).join(', ')}</span></li>)}</ul> : <span className="sub">Nobody owns anything here yet.</span>}
        </section>
      </div>
      {d.products.length > 0 && (
        <section className="panel" style={{ marginBottom: 16 }} aria-label="Data products">
          <h2>Data products</h2>
          <div className="table-wrap"><table>
            <thead><tr><th>Product</th><th>Status</th><th>Owner</th><th>Models</th><th>Used by</th></tr></thead>
            <tbody>{d.products.map((p) => <tr key={p.name}><td><Link to={`/p/${projectId}/products/${encodeURIComponent(p.name)}`}><b>{p.title}</b></Link><div className="sub">{plainText(p.description ?? '', 140)}</div></td><td><ProductStatus value={p.status} /></td><td>{p.owner ?? <span className="sub">–</span>}</td><td>{p.models}</td><td>{p.readers}</td></tr>)}</tbody>
          </table></div>
        </section>
      )}
      <div className="grid g2" style={{ marginBottom: 16, alignItems: 'start' }}>
        <section className="panel" aria-label="Models and sources">
          <h2>Models and sources</h2>
          {d.models.length + d.sources.length ? (
            <div className="table-wrap" style={{ maxHeight: 420 }}><table>
              <thead><tr><th>Name</th><th>Owner</th><th>Status</th><th>Read by</th></tr></thead>
              <tbody>
                {d.models.map((m) => <tr key={m.unique_id}><td><Link to={node(m.unique_id)}>{m.name}</Link></td><td>{m.owner ?? <span className="sub">–</span>}</td><td><CertBadge value={m.certification as 'draft'} /></td><td>{m.readers}</td></tr>)}
                {d.sources.map((s) => <tr key={s.unique_id}><td><Link to={node(s.unique_id)}>{s.name}</Link></td><td>{s.owner ?? <span className="sub">–</span>}</td><td><span className="badge">source</span></td><td /></tr>)}
              </tbody>
            </table></div>
          ) : <Empty>No model or source names this domain.</Empty>}
        </section>
        <div className="stack">
          <section className="panel" aria-label="Business terms">
            <h2>Business terms</h2>
            {d.terms.length ? <dl className="terms">{d.terms.map((t) => <div key={t.id}><dt><Link to={`/p/${projectId}/glossary?term=${t.id}`}>{t.name}</Link>{t.status !== 'approved' && <span className="badge" style={{ marginLeft: 6 }}>{t.status}</span>}</dt><dd>{plainText(t.definition, 160)}</dd></div>)}</dl>
              : <Empty>None yet.{can('steward') && <> Add one in the <Link to={`/p/${projectId}/glossary`}>glossary</Link>.</>}</Empty>}
          </section>
          <section className="panel" aria-label="Data contracts">
            <h2>Data contracts</h2>
            {d.contracts.length ? <div className="table-wrap"><table><tbody>{d.contracts.map((x) => <tr key={x.name}><td><Link to={`/p/${projectId}/contracts/${encodeURIComponent(x.name)}`}>{x.name}</Link> <span className="sub">v{x.version}</span></td><td><ContractStatus value={x.status} /> <CheckStatus value={x.health ?? undefined} /></td><td className="sub">{x.consumers} {x.consumers === 1 ? 'consumer' : 'consumers'}</td></tr>)}</tbody></table></div> : <Empty>None yet.</Empty>}
          </section>
        </div>
      </div>
    </>
  )
}
