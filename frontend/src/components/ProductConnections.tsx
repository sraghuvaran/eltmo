import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { ErrorBox } from './common'
import { TextDiff } from './diff'

export interface ProductLink {
  from: string; from_name: string; from_column: string; to: string; to_name: string; to_column: string
  sources: ('semantic model' | 'test' | 'foreign key')[]; entity: string | null; usable: boolean; saved: boolean; can_draft: boolean
}
export interface Connections { links: ProductLink[]; guesses: ProductLink[]; alone: { unique_id: string; name: string; outside: string[] }[]; keys: Record<string, string[]> }
interface Draft { entity: string; files: { path: string; before: string; after: string }[]; notes: string[]; mark: string }

const keyOf = (l: ProductLink) => [l.from, l.from_column, l.to, l.to_column].join(' ')
const SAYS = { 'semantic model': 'semantic model', test: 'relationships test', 'foreign key': 'foreign key' }

/** How the models of a product join, what says so, and whether metrics can use it. What is missing is drafted for a person to read and save. */
export default function ProductConnections({ projectId, name, connections: c, canEdit, nodeLink, onSaved }: {
  projectId: string; name: string; connections: Connections; canEdit: boolean; nodeLink: (uid: string) => string; onSaved: () => void
}) {
  const url = `/api/projects/${projectId}/products/${encodeURIComponent(name)}/connection`
  const [open, setOpen] = useState<string | null>(null)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [saved, setSaved] = useState<string[]>([])
  const body = (l: ProductLink) => ({ from: l.from, from_column: l.from_column, to: l.to, to_column: l.to_column })
  const look = async (l: ProductLink) => {
    setOpen(keyOf(l)); setDraft(null); setErr(null); setSaved([]); setBusy(true)
    try { setDraft(await api.post<Draft>(`${url}/draft`, body(l))) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const save = async (l: ProductLink) => {
    if (!draft) return
    setErr(null); setBusy(true)
    try {
      setSaved((await api.post<{ files: string[] }>(url, { ...body(l), mark: draft.mark })).files)
      setOpen(null); setDraft(null); onSaved()
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const row = (l: ProductLink, guess = false) => {
    const on = open === keyOf(l)
    return (
      <li key={keyOf(l)}>
        <div className="product-join">
          <span className="product-join-path">
            <Link to={nodeLink(l.from)}><b>{l.from_name}</b></Link><span className="mono">.{l.from_column}</span> <span aria-label="connects to">→</span> <Link to={nodeLink(l.to)}><b>{l.to_name}</b></Link><span className="mono">.{l.to_column}</span>
          </span>
          {l.usable ? <span className="badge b-ok">metrics can use it</span> : l.saved ? <span className="badge b-info">saved, counts after the next build</span>
            : <span className="badge b-warn">{guess ? 'a guess' : 'not usable by metrics yet'}</span>}
          <span className="sub">{guess ? 'The column names match. Nothing in the project says so.' : `From a ${l.sources.map((s) => SAYS[s]).join(', a ')}`}</span>
          {canEdit && l.can_draft && !on && <button type="button" className="sm" disabled={busy} aria-label={`Set up ${l.from_name} to ${l.to_name}`} onClick={() => void look(l)}>Set it up</button>}
        </div>
        {on && (
          <div className="product-join-draft">
            <ErrorBox error={err} />
            {busy && !draft && <p className="sub" role="status">Working out what is missing…</p>}
            {draft && <>
              <p>Adds the entity <b>{draft.entity}</b> to both tables, so that metrics of one can be split by the fields of the other. Read it before you save it.</p>
              {draft.notes.map((n) => <div key={n} className="notice">{n}</div>)}
              {draft.files.map((f) => <div key={f.path}><div className="mono sub">{f.path}</div><TextDiff before={f.before} after={f.after} /></div>)}
            </>}
            <div className="row">
              {draft && <button type="button" className="primary" disabled={busy} onClick={() => void save(l)}>Save to my workspace</button>}
              <button type="button" onClick={() => { setOpen(null); setDraft(null); setErr(null) }}>Cancel</button>
            </div>
          </div>
        )}
      </li>
    )
  }
  return (
    <section className="panel" aria-label="How these tables connect" style={{ marginBottom: 16 }}>
      <h2>How these tables connect</h2>
      {saved.length > 0 && <div className="notice" role="status">Saved to <span className="mono">{saved.join(', ')}</span>. Build the project to use it, and commit it from the Git page so it reaches the team.</div>}
      {c.links.length > 0 && <ul className="product-joins">{c.links.map((l) => row(l))}</ul>}
      {c.links.some((l) => !l.usable && !l.saved) && <p className="hint">Explore and Ask join tables on the entities of semantic models only. A test or a foreign key says that two tables belong together, but metrics cannot use it.</p>}
      {c.alone.length > 0 && <>
        <h3 style={{ marginTop: 14 }}>Not connected to the rest</h3>
        <ul className="product-joins">{c.alone.map((a) => <li key={a.unique_id}><Link to={nodeLink(a.unique_id)}><b>{a.name}</b></Link> <span className="sub">{a.outside.length ? `Connects to ${a.outside.join(', ')}, which ${a.outside.length > 1 ? 'are' : 'is'} not in this product.` : 'No semantic model, relationships test or foreign key ties it to another table here.'}</span></li>)}</ul>
      </>}
      {c.guesses.length > 0 && <><h3 style={{ marginTop: 14 }}>Possible connections</h3><ul className="product-joins">{c.guesses.map((l) => row(l, true))}</ul></>}
      {!c.links.length && !c.alone.length && <p className="sub">This product has one table, so there is nothing to connect.</p>}
    </section>
  )
}
