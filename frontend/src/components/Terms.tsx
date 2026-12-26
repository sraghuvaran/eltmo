import { Link } from 'react-router-dom'
import { plainText } from './Markdown'

export interface BusinessTerm {
  id: number; name: string; definition: string; status: string
  related: { id: number; name: string; how: string }[]
  on?: { unique_id: string; name: string; column: string | null }[]
}

/** Glossary terms where they are used: what each means, how it belongs with others and, on a product, where it is. */
export function TermList({ projectId, terms }: { projectId: string; terms: BusinessTerm[] }) {
  const to = (id: number) => `/p/${projectId}/glossary?term=${id}`
  return (
    <dl className="terms">
      {terms.map((t) => (
        <div key={t.id}>
          <dt><Link to={to(t.id)}>{t.name}</Link>{t.status !== 'approved' && <span className="badge" style={{ marginLeft: 6 }}>{t.status}</span>}</dt>
          <dd>
            {plainText(t.definition, 300)}
            {t.related.length > 0 && <div className="sub">{t.related.map((r, i) => <span key={`${r.how}${r.id}`}>{i ? ' · ' : ''}{r.how[0].toUpperCase() + r.how.slice(1)}{r.how === 'related' ? ' to' : ''} <Link to={to(r.id)}>{r.name}</Link></span>)}</div>}
            {!!t.on?.length && <div className="sub">In {t.on.map((l) => (l.column ? `${l.name}.${l.column}` : l.name)).join(', ')}</div>}
          </dd>
        </div>
      ))}
    </dl>
  )
}

/** A business domain, wherever it is named, leads to the page of that domain. */
export function DomainLink({ projectId, name, plain }: { projectId?: string; name: string; plain?: boolean }) {
  return <Link to={`/p/${projectId}/governance/domains/${encodeURIComponent(name)}`} className={plain ? undefined : 'badge b-info'}>{plain ? name : `domain: ${name}`}</Link>
}
