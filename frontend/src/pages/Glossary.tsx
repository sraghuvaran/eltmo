import Icon from '../components/Icon'
import Markdown, { plainText } from '../components/Markdown'
import { useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Loading } from '../components/common'
import { ResizableGrid } from '../components/panes'
import { ActionBar } from '../components/ui'
import Combobox from '../components/Combobox'
import { opts, ownerOptions, usePickLists } from '../components/pickLists'

type Status = 'draft' | 'approved' | 'deprecated'
interface TermLink { unique_id: string; column: string | null; name: string; resource_type: string; missing?: boolean }
interface Relation { id: number; name: string; how: string; kind: string; mine: boolean; status: string }
const KINDS: [string, string][] = [['part_of', 'is part of'], ['calculated_from', 'is calculated from'], ['replaced_by', 'is replaced by'], ['related', 'is related to']]
interface Term {
  related: Relation[]
  id: number; name: string; definition: string; synonyms: string[]; owner: string | null; domain: string | null
  status: Status; links: TermLink[]; approved_by: string | null; updated_by: string | null; updated_at: string | null
}
interface GlossaryInfo { terms: Term[]; can_approve: boolean }
interface CatalogNode { unique_id: string; name: string; resource_type: string; source_name?: string }

const STATUS_CLASS: Record<Status, string> = { draft: 'b-info', approved: 'b-ok', deprecated: 'b-warn' }
const linkLabel = (l: { name: string; column: string | null }) => (l.column ? `${l.name}.${l.column}` : l.name)

function TermForm({ projectId, term, terms, onDone }: { projectId: string; term?: Term; terms: Term[]; onDone: (t?: Term) => void }) {
  const [name, setName] = useState(term?.name ?? '')
  const [definition, setDefinition] = useState(term?.definition ?? '')
  const [synonyms, setSynonyms] = useState((term?.synonyms ?? []).join(', '))
  const [owner, setOwner] = useState(term?.owner ?? '')
  const [domain, setDomain] = useState(term?.domain ?? '')
  const [links, setLinks] = useState<{ unique_id: string; column: string | null; name: string }[]>(term?.links ?? [])
  const [related, setRelated] = useState<{ id: number; kind: string }[]>((term?.related ?? []).filter((r) => r.mine).map(({ id, kind }) => ({ id, kind })))
  const [kind, setKind] = useState('part_of')
  const [other, setOther] = useState('')
  const [pick, setPick] = useState('')
  const [column, setColumn] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const { data: catalog } = useApi<{ nodes: CatalogNode[] }>(`/api/projects/${projectId}/catalog`)
  const picks = usePickLists(projectId)
  const nodes = catalog?.nodes ?? []
  const pickedNode = nodes.find((n) => n.unique_id === pick)
  const pickedColumns = pickedNode ? (picks?.columns[pickedNode.resource_type === 'source' && pickedNode.source_name ? `${pickedNode.source_name}.${pickedNode.name}` : pickedNode.name] ?? []) : []

  const addLink = () => {
    const n = nodes.find((x) => x.unique_id === pick)
    if (!n) return
    const col = column.trim().toLowerCase() || null
    if (!links.some((l) => l.unique_id === n.unique_id && l.column === col)) setLinks([...links, { unique_id: n.unique_id, column: col, name: n.name }])
    setPick('')
    setColumn('')
  }
  const save = async () => {
    setErr(null)
    const body = { name, definition, synonyms: synonyms.split(',').map((s) => s.trim()).filter(Boolean), owner, domain, links: links.map(({ unique_id, column }) => ({ unique_id, column })), related }
    try {
      const saved = term ? await api.put<Term>(`/api/glossary/${term.id}`, body) : await api.post<Term>(`/api/projects/${projectId}/glossary`, body)
      onDone(saved)
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <h3 style={{ marginTop: 0 }}>{term ? `Edit ${term.name}` : 'New term'}</h3>
      <ErrorBox error={err} />
      <div className="row">
        <div className="field" style={{ flex: 2 }}><label>Term</label><input value={name} onChange={(e) => setName(e.target.value)} placeholder="Net revenue" /></div>
        <div className="field" style={{ flex: 1 }}><label>Domain</label><Combobox freeText whole ariaLabel="Domain" value={domain} onChange={setDomain} options={opts(picks?.domains)} placeholder="Pick or type, e.g. Finance" /></div>
        <div className="field" style={{ flex: 1 }}><label>Owner</label><Combobox freeText whole ariaLabel="Owner" value={owner} onChange={setOwner} options={[...ownerOptions(picks), ...opts(picks?.teams, 'team')]} placeholder="Pick a person or team" /></div>
      </div>
      <div className="field">
        <label>Definition</label>
        <textarea rows={4} value={definition} onChange={(e) => setDefinition(e.target.value)} placeholder="Gross order value minus discounts, refunds and tax." />
        {term?.status === 'approved' && <div className="hint">Changing the name or definition of an approved term sends it back to draft unless you are a project admin.</div>}
      </div>
      <div className="field"><label>Synonyms</label><input value={synonyms} onChange={(e) => setSynonyms(e.target.value)} placeholder="Comma separated, e.g. net sales, revenue" /></div>
      <div className="field">
        <label>Other terms it belongs with</label>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 6 }}>
          {related.length === 0 && <span className="sub">None yet. For example, Net revenue is part of Revenue.</span>}
          {related.map((r) => {
            const label = `${KINDS.find(([k]) => k === r.kind)?.[1]} ${terms.find((t) => t.id === r.id)?.name ?? 'a deleted term'}`
            return <span key={r.id} className="badge">{label}<button className="icon ghost" aria-label={`Remove ${label}`} onClick={() => setRelated(related.filter((x) => x !== r))}>×</button></span>
          })}
        </div>
        <div className="row">
          <select aria-label="How it belongs" style={{ flex: 1 }} value={kind} onChange={(e) => setKind(e.target.value)}>{KINDS.map(([k, label]) => <option key={k} value={k}>{label[0].toUpperCase() + label.slice(1)}</option>)}</select>
          <Combobox style={{ flex: 2 }} ariaLabel="Other term" value={other} onChange={setOther} placeholder="Choose a term…"
            options={terms.filter((t) => t.id !== term?.id && !related.some((r) => r.id === t.id)).map((t) => ({ value: String(t.id), label: t.name, hint: t.domain ?? undefined }))} />
          <button disabled={!other} onClick={() => { setRelated([...related, { id: Number(other), kind }]); setOther('') }}>Add relation</button>
        </div>
      </div>
      <div className="field">
        <label>Linked models, columns and metrics</label>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, marginBottom: 6 }}>
          {links.length === 0 && <span className="sub">None yet. Link the models, columns or metrics that hold this term.</span>}
          {links.map((l) => (
            <span key={`${l.unique_id}:${l.column}`} className="badge">
              {linkLabel(l)}
              <button className="icon ghost" aria-label={`Remove ${linkLabel(l)}`} onClick={() => setLinks(links.filter((x) => x !== l))}>×</button>
            </span>
          ))}
        </div>
        <div className="row">
          <Combobox style={{ flex: 2 }} ariaLabel="Model, source or metric" value={pick} onChange={(v) => { setPick(v); setColumn('') }} placeholder="Choose a model, source or metric…"
            options={nodes.map((n) => ({ value: n.unique_id, label: n.name, hint: n.resource_type.replace('_', ' ') }))} />
          <Combobox style={{ flex: 1 }} ariaLabel="Column" value={column} onChange={setColumn} placeholder="Column (optional)" emptyText="No columns known"
            options={[{ value: '', label: 'Whole model (no column)' }, ...opts(pickedColumns)]} />
          <button onClick={addLink} disabled={!pick}>Add link</button>
        </div>
      </div>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button onClick={() => onDone()}>Cancel</button>
        <button className="primary" onClick={save}>{term ? 'Save' : 'Add term'}</button>
      </div>
    </div>
  )
}

function Suggestions({ term, onAdded }: { term: Term; onAdded: () => void }) {
  const { data } = useApi<{ unique_id: string; column: string | null; name: string; resource_type: string }[]>(`/api/glossary/${term.id}/suggestions`, [term.links.length])
  const [err, setErr] = useState<string | null>(null)
  if (!data?.length) return null
  const add = async (s: { unique_id: string; column: string | null }) => {
    try {
      await api.put(`/api/glossary/${term.id}`, { ...term, links: [...term.links.map(({ unique_id, column }) => ({ unique_id, column })), s] })
      onAdded()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <div style={{ marginTop: 12 }}>
      <div className="sub" style={{ marginBottom: 6 }}>Suggested links, from names that match the term or a synonym:</div>
      <ErrorBox error={err} />
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
        {data.map((s) => (
          <button key={`${s.unique_id}:${s.column}`} className="icon" onClick={() => add(s)}>+ {linkLabel(s)}</button>
        ))}
      </div>
    </div>
  )
}

function ImportBox({ projectId, onDone }: { projectId: string; onDone: (msg: string) => void }) {
  const [text, setText] = useState('')
  const [err, setErr] = useState<string | null>(null)
  const go = async () => {
    setErr(null)
    try {
      const r = await api.post<{ created: number; updated: number }>(`/api/projects/${projectId}/glossary/import`, { yaml: text })
      onDone(`Imported ${r.created} new and ${r.updated} updated terms.`)
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <h3 style={{ marginTop: 0 }}>Import glossary.yml</h3>
      <ErrorBox error={err} />
      <div className="field">
        <textarea rows={8} className="mono" value={text} onChange={(e) => setText(e.target.value)} placeholder={'glossary:\n  - name: Net revenue\n    definition: Gross order value minus discounts and refunds.\n    links:\n      - unique_id: model.retail_demo.fct_orders\n        column: net_revenue'} />
        <div className="hint">Terms with the same name are updated. Approved terms stay approved only when a project admin imports them.</div>
      </div>
      <div className="row" style={{ justifyContent: 'flex-end' }}>
        <button onClick={() => onDone('')}>Cancel</button>
        <button className="primary" onClick={go} disabled={!text.trim()}>Import</button>
      </div>
    </div>
  )
}

export default function Glossary() {
  const { projectId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const session = useSession()
  const canEdit = session.can('steward')
  const { data, error, reload } = useApi<GlossaryInfo>(`/api/projects/${projectId}/glossary`)
  const [q, setQ] = useState('')
  const [status, setStatus] = useState<Status | ''>('')
  const [domain, setDomain] = useState('')
  const [mode, setMode] = useState<'' | 'new' | 'edit' | 'import'>('')
  const [err, setErr] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  const selectedId = Number(params.get('term')) || null
  const terms = useMemo(() => data?.terms ?? [], [data])
  const domains = useMemo(() => [...new Set(terms.map((t) => t.domain).filter(Boolean))].sort() as string[], [terms])
  const shown = terms.filter((t) => {
    if (status && t.status !== status) return false
    if (domain && t.domain !== domain) return false
    const s = q.trim().toLowerCase()
    return !s || [t.name, t.definition, ...t.synonyms, ...t.links.map(linkLabel)].some((x) => x.toLowerCase().includes(s))
  })
  const selected = terms.find((t) => t.id === selectedId) ?? null
  const select = (id: number | null) => {
    setMode('')
    setParams(id ? { term: String(id) } : {})
  }
  const act = async (fn: () => Promise<unknown>) => {
    setErr(null)
    try {
      await fn()
      await reload()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const counts = { draft: 0, approved: 0, deprecated: 0 } as Record<Status, number>
  terms.forEach((t) => counts[t.status]++)

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Business glossary</h1>
          <p className="sub">What the business means by each term, and which models, columns and metrics hold it. Terms show on each model's catalog page.</p>
        </div>
        <ActionBar>
          <a className="button" href={`/api/projects/${projectId}/glossary/export`} download="glossary.yml">Export YAML</a>
          {session.can('developer') && <button onClick={() => setMode(mode === 'import' ? '' : 'import')}>Import YAML</button>}
          {canEdit && <button className="primary" onClick={() => { setMode('new'); setParams({}) }}><Icon name="plus" size={14} /> New term</button>}
        </ActionBar>
      </div>
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {notice && <div className="notice" onClick={() => setNotice('')}>{notice}</div>}
      {mode === 'import' && <ImportBox projectId={projectId} onDone={(msg) => { setMode(''); if (msg) { setNotice(msg); reload() } }} />}
      {mode === 'new' && <TermForm projectId={projectId} terms={terms} onDone={(t) => { setMode(''); if (t) { reload(); setParams({ term: String(t.id) }) } }} />}

      <div className="row" style={{ marginBottom: 12 }}>
        <input style={{ flex: 2 }} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search terms, definitions, synonyms and links" />
        <select value={status} onChange={(e) => setStatus(e.target.value as Status | '')}>
          <option value="">All statuses ({terms.length})</option>
          {(['approved', 'draft', 'deprecated'] as Status[]).map((s) => <option key={s} value={s}>{s[0].toUpperCase() + s.slice(1)} ({counts[s]})</option>)}
        </select>
        {domains.length > 0 && (
          <select value={domain} onChange={(e) => setDomain(e.target.value)}>
            <option value="">All domains</option>
            {domains.map((d) => <option key={d}>{d}</option>)}
          </select>
        )}
      </div>

      {data && terms.length === 0 && mode !== 'new' && (
        <Empty>No terms yet. {canEdit ? 'Add the first one with New term, or import a glossary.yml.' : 'A data steward or developer can add them.'}</Empty>
      )}

      <ResizableGrid id="glossary-detail" side="right" def={420} min={300} max={720} align="start">
        {shown.length > 0 ? (
          <div className="panel" style={{ padding: 0, overflowX: 'auto' }}>
            <table style={{ width: '100%' }}>
              <thead><tr><th>Term</th><th>Domain</th><th>Status</th><th>Links</th></tr></thead>
              <tbody>
                {shown.map((t) => (
                  <tr key={t.id} onClick={() => select(t.id)} style={{ cursor: 'pointer', background: t.id === selectedId ? 'var(--accent-soft)' : undefined }}>
                    <td>
                      <b>{t.name}</b>
                      <div className="sub" style={{ fontSize: 12.5, display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{plainText(t.definition, 240)}</div>
                    </td>
                    <td>{t.domain ?? <span className="sub">—</span>}</td>
                    <td><span className={`badge ${STATUS_CLASS[t.status]}`}>{t.status}</span></td>
                    <td>{t.links.length}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : <div />}
        {selected ? (<>
        {selected && mode === 'edit' && <TermForm projectId={projectId} term={selected} terms={terms} onDone={(t) => { setMode(''); if (t) reload() }} />}
        {selected && mode !== 'edit' && (
          <div className="panel">
            <div style={{ display: 'flex', justifyContent: 'space-between', gap: 10, alignItems: 'start' }}>
              <div>
                <h2 style={{ margin: 0 }}>{selected.name} <span className={`badge ${STATUS_CLASS[selected.status]}`}>{selected.status}</span></h2>
                <div className="sub" style={{ marginTop: 4 }}>
                  {[selected.domain, selected.owner && `Owner ${selected.owner}`, selected.approved_by && selected.status === 'approved' && `Approved by ${selected.approved_by}`].filter(Boolean).join(' · ')}
                </div>
              </div>
              <button className="ghost" onClick={() => select(null)} aria-label="Close">×</button>
            </div>
            <Markdown text={selected.definition} projectId={projectId} />
            {selected.synonyms.length > 0 && <p><span className="sub">Also called </span>{selected.synonyms.join(', ')}</p>}
            {selected.related.length > 0 && (
              <>
                <h3>Belongs with</h3>
                <ul style={{ paddingLeft: 18, margin: 0 }}>
                  {selected.related.map((r) => (
                    <li key={`${r.how}:${r.id}`}>{r.how[0].toUpperCase() + r.how.slice(1)}{r.how === 'related' ? ' to' : ''} <button className="link" onClick={() => select(r.id)}>{r.name}</button>
                      {r.status !== 'approved' && <span className="sub"> ({r.status})</span>}</li>
                  ))}
                </ul>
              </>
            )}
            <h3>Where it lives</h3>
            {selected.links.length === 0 && <div className="sub">Not linked to anything yet.</div>}
            <ul style={{ paddingLeft: 18, margin: 0 }}>
              {selected.links.map((l) => (
                <li key={`${l.unique_id}:${l.column}`}>
                  <Link to={`/p/${projectId}/catalog/${encodeURIComponent(l.unique_id)}`}>{linkLabel(l)}</Link>{' '}
                  <span className="sub">{l.resource_type.replace('_', ' ')}{l.column ? ' column' : ''}</span>
                  {l.missing && <span className="badge b-warn" style={{ marginLeft: 6 }}>not in project</span>}
                </li>
              ))}
            </ul>
            {canEdit && <Suggestions term={selected} onAdded={reload} />}
            <div className="sub" style={{ fontSize: 12.5, marginTop: 12 }}>Updated {fmtTime(selected.updated_at)}{selected.updated_by ? ` by ${selected.updated_by}` : ''}</div>
            <div className="row" style={{ marginTop: 12, flexWrap: 'wrap' }}>
              {canEdit && <button onClick={() => setMode('edit')}>Edit</button>}
              {data?.can_approve && selected.status !== 'approved' && (
                <button className="primary" onClick={() => act(() => api.post(`/api/glossary/${selected.id}/status`, { status: 'approved' }))}>Approve</button>
              )}
              {data?.can_approve && selected.status !== 'deprecated' && (
                <button onClick={() => act(() => api.post(`/api/glossary/${selected.id}/status`, { status: 'deprecated' }))}>Deprecate</button>
              )}
              {data?.can_approve && selected.status === 'deprecated' && (
                <button onClick={() => act(() => api.post(`/api/glossary/${selected.id}/status`, { status: 'draft' }))}>Back to draft</button>
              )}
              {session.canProject('admin') && (
                <button className="danger" onClick={() => window.confirm(`Delete the glossary term ${selected.name}? Links from models and columns to it are removed.`) && act(async () => { await api.del(`/api/glossary/${selected.id}`); select(null) })}>Delete</button>
              )}
            </div>
          </div>
        )}
        </>) : null}
      </ResizableGrid>
    </>
  )
}
