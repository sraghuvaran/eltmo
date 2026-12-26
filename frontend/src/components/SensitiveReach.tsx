import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { useSession } from './auth'
import { Empty, ErrorBox, Loading, SensitivityBadge, useApi } from './common'
import Icon from './Icon'
import { safeUrl } from './safeUrl'

interface Place { name: string; url?: string | null; columns: string[] }
interface Row {
  unique_id: string; table: string; source: string | null; type: string; column: string; level: string
  models: { unique_id: string; name: string; columns: string[]; untagged: string[] }[]
  reports: Place[]; dashboards: Place[]; exposures: { unique_id: string; name: string }[]
  people: { name: string; sees_values: boolean }[]
}

const count = (n: number) => (n ? n.toLocaleString() : <span className="sub">–</span>)

/** Each tagged column with every model, report, dashboard and person it reaches. */
export default function SensitiveReach({ projectId }: { projectId: string }) {
  const { can } = useSession()
  const { data, error } = useApi<{ built: boolean; days: number; columns: Row[]; problem: string | null; masked: boolean }>(can('viewer') ? `/api/projects/${projectId}/usage/sensitive` : null)
  const [open, setOpen] = useState<string | null>(null)
  const [all, setAll] = useState(false)
  if (!can('viewer')) return null
  const node = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  const place = (p: Place) => {
    const url = safeUrl(p.url)
    return !url ? p.name : url.startsWith('/') ? <Link to={url}>{p.name}</Link> : <a href={url} target="_blank" rel="noreferrer noopener">{p.name}</a>
  }
  const rows = data?.columns ?? []
  const shown = all ? rows : rows.slice(0, 12)
  return (
    <section className="panel" style={{ marginBottom: 16 }} aria-label="Where sensitive data goes">
      <h2>Where sensitive data goes</h2>
      <p className="hint">Every tagged column, from the first table it is in, with what it is copied or calculated into. Tag a column further on public or internal when it no longer holds sensitive data, and it stops there.</p>
      <ErrorBox error={error} />
      {!data && !error && <Loading />}
      {data?.problem && <div className="notice">{data.problem}</div>}
      {data && !rows.length && <Empty>No column is tagged as confidential, restricted or PII yet.</Empty>}
      {rows.length > 0 && (
        <div className="table-wrap"><table>
          <thead><tr><th>Column</th><th>Level</th><th>Models</th><th>Reports</th><th>Dashboards</th><th>People, {data!.days} days</th></tr></thead>
          <tbody>
            {shown.map((r) => {
              const id = `${r.unique_id}.${r.column}`, on = open === id
              return (
                <Fragment key={id}>
                  <tr>
                    <td><button className="link reach-open" aria-expanded={on} onClick={() => setOpen(on ? null : id)}><Icon name="chevron" size={12} /> <span>{r.source ? `${r.source}.` : ''}{r.table}.<b>{r.column}</b></span></button></td>
                    <td><SensitivityBadge level={r.level} /></td>
                    <td>{count(r.models.length)}</td><td>{count(r.reports.length)}</td><td>{count(r.dashboards.length + r.exposures.length)}</td><td>{count(r.people.length)}</td>
                  </tr>
                  {on && (
                    <tr><td colSpan={6}>
                      <div className="reach">
                        <div><h3>Starts in</h3><Link to={node(r.unique_id)}>{r.table}</Link> <span className="sub">{r.type}</span></div>
                        <div><h3>Models</h3>{r.models.length ? <ul>{r.models.map((m) => <li key={m.unique_id}><Link to={node(m.unique_id)}>{m.name}</Link> <span className="sub">{m.columns.join(', ')}</span>{m.untagged.length > 0 && <span className="badge b-warn">not tagged there</span>}</li>)}</ul> : <span className="sub">No model carries it on.</span>}</div>
                        <div><h3>Reports and dashboards</h3>{r.reports.length + r.dashboards.length + r.exposures.length ? <ul>
                          {[...r.reports, ...r.dashboards].map((p) => <li key={p.name + p.url}>{place(p)} <span className="sub">{p.columns.join(', ')}</span></li>)}
                          {r.exposures.map((e) => <li key={e.unique_id}><Link to={node(e.unique_id)}>{e.name}</Link> <span className="sub">reads a table that holds it</span></li>)}
                        </ul> : <span className="sub">None shows it.</span>}</div>
                        <div><h3>People</h3>{r.people.length ? <ul>{r.people.map((p) => <li key={p.name}>{p.name} <span className="sub">{p.sees_values ? 'sees the real values' : 'sees them masked'}</span></li>)}</ul> : <span className="sub">Nobody queried a table that holds it.</span>}</div>
                      </div>
                    </td></tr>
                  )}
                </Fragment>
              )
            })}
          </tbody>
        </table></div>
      )}
      {rows.length > 12 && <button className="link" onClick={() => setAll(!all)}>{all ? 'Show fewer' : `Show all ${rows.length}`}</button>}
    </section>
  )
}
