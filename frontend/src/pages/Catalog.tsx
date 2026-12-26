import { useMemo, useState } from 'react'
import { plainText } from '../components/Markdown'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import type { NodeSummary, Project } from '../api'
import Icon from '../components/Icon'
import { CertBadge, ErrorBox, HealthBadge, NeedsArtifacts, Status, useApi, Pending } from '../components/common'
import { ResizableGrid } from '../components/panes'

const TYPES = ['model', 'source', 'seed', 'snapshot', 'exposure', 'metric', 'semantic_model', 'test']
const QUICK: [string, string, (n: NodeSummary) => boolean][] = [
  ['unhealthy', 'Unhealthy data', (n) => ['failing', 'warning'].includes(n.health?.status ?? '')],
  ['failing', 'Failing now', (n) => ['error', 'fail', 'runtime error'].includes(n.last_run?.status ?? '')],
  ['undocumented', 'No description', (n) => !n.description],
  ['untested', 'No tests', (n) => n.resource_type === 'model' && !n.test_count],
  ['contract', 'Contract enforced', (n) => !!n.contract_enforced],
  ['public', 'Public models', (n) => n.resource_type === 'model' && n.access === 'public'],
  ['unowned', 'No owner', (n) => n.resource_type === 'model' && !n.owner && !n.group],
  ['certified', 'Certified', (n) => n.certification === 'certified'],
  ['deprecated', 'Deprecated', (n) => n.certification === 'deprecated'],
  ['sensitive', 'Has sensitive columns', (n) => !!n.sensitive_columns],
]

export default function Catalog() {
  const { projectId } = useParams()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const { data, error } = useApi<{ nodes: NodeSummary[]; artifacts: Project['artifacts'] }>(`/api/projects/${projectId}/catalog`)
  const q = params.get('q') ?? ''
  const type = params.get('type') ?? 'model'
  const folder = params.get('folder') ?? ''
  const quick = params.get('quick') ?? ''
  const withPkgs = params.get('pkgs') === '1'
  const [tag, setTag] = useState('')
  // several keys at once: two separate calls would each start from the same old params and the second would undo the first
  const update = (k: string, v: string, also: Record<string, string> = {}) => {
    const next = new URLSearchParams(params)
    for (const [key, val] of Object.entries({ [k]: v, ...also })) { if (val) next.set(key, val); else next.delete(key) }
    setParams(next, { replace: true })
  }

  const ofType = useMemo(() => (data?.nodes ?? []).filter((n) => (!type || n.resource_type === type) && (withPkgs || !n.from_package)), [data, type, withPkgs])
  const counts = useMemo(() => {
    const c: Record<string, number> = {}
    data?.nodes.filter((n) => withPkgs || !n.from_package).forEach((n) => (c[n.resource_type] = (c[n.resource_type] ?? 0) + 1))
    return c
  }, [data, withPkgs])
  const pkgCount = useMemo(() => (data?.nodes ?? []).filter((n) => n.from_package).length, [data])
  const folders = useMemo(() => {
    const f: Record<string, number> = {}
    ofType.forEach((n) => { const top = (n.folder ?? '').split('/').slice(0, 2).join('/'); if (top) f[top] = (f[top] ?? 0) + 1 })
    return Object.entries(f).sort()
  }, [ofType])
  const tags = useMemo(() => [...new Set(data?.nodes.flatMap((n) => n.tags) ?? [])].sort(), [data])
  const rows = useMemo(() => {
    const needle = q.toLowerCase()
    const qf = QUICK.find(([k]) => k === quick)?.[2]
    return ofType.filter(
      (n) =>
        (!folder || (n.folder ?? '').startsWith(folder)) &&
        (!tag || n.tags.includes(tag)) &&
        (!qf || qf(n)) &&
        (!needle || [n.name, n.description, n.unique_id, n.relation_name, n.owner, n.team, n.domain, n.group, n.label].join(' ').toLowerCase().includes(needle)),
    )
  }, [ofType, q, folder, tag, quick])

  if (error) return <ErrorBox error={error} />
  if (!data) return <Pending error={error} />
  if (!data.artifacts['manifest.json'].exists) return <NeedsArtifacts projectId={Number(projectId)} />

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Catalog</h1>
          <div className="sub">
            Every model, source and metric in the project{!data.artifacts['catalog.json'].exists && '. Run "Refresh docs" on Home to add column types and row counts'}.
          </div>
        </div>
      </div>
      <ResizableGrid id="catalog-facets" side="left" def={220} min={150} max={420} collapsible>
        <div className="stack">
          <div className="panel facet-card">
            <h3 style={{ padding: '0 8px' }}>Type</h3>
            <div className="facets">
              {TYPES.filter((t) => counts[t]).map((t) => (
                <button key={t} className={type === t ? 'on' : ''} onClick={() => update('type', t, { folder: '' })}>
                  <span>{t.replace('_', ' ')}s</span><span className="sub">{counts[t]}</span>
                </button>
              ))}
            </div>
          {folders.length > 1 && (
            <div>
              <h3 style={{ padding: '0 8px' }}>Folder</h3>
              <div className="facets">
                <button className={!folder ? 'on' : ''} onClick={() => update('folder', '')}><span>All</span><span className="sub">{ofType.length}</span></button>
                {folders.map(([f, c]) => (
                  <button key={f} className={folder === f ? 'on' : ''} onClick={() => update('folder', f)}>
                    <span className="row" style={{ gap: 6 }}><Icon name="folder" size={13} />{f}</span><span className="sub">{c}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
          <div>
            <h3 style={{ padding: '0 8px' }}>Show only</h3>
            <div className="facets">
              {QUICK.map(([k, label, fn]) => (
                <button key={k} className={quick === k ? 'on' : ''} onClick={() => update('quick', quick === k ? '' : k)}>
                  <span>{label}</span><span className="sub">{ofType.filter(fn).length}</span>
                </button>
              ))}
            </div>
          </div>
          </div>
        </div>
        <div style={{ minWidth: 0 }}>
          <div className="toolbar">
            <div className="search-box">
              <Icon name="search" />
              <input placeholder="Search by name, description, owner or table…" value={q} onChange={(e) => update('q', e.target.value)} />
            </div>
            {tags.length > 0 && (
              <select value={tag} onChange={(e) => setTag(e.target.value)}>
                <option value="">Any tag</option>
                {tags.map((t) => <option key={t}>{t}</option>)}
              </select>
            )}
            {pkgCount > 0 && (
              <label className="row" style={{ gap: 6 }} title="Models, sources and tests that come from dbt packages such as Elementary or dbt_utils">
                <input type="checkbox" checked={withPkgs} onChange={(e) => update('pkgs', e.target.checked ? '1' : '')} />
                <span className="sub">Include {pkgCount} from packages</span>
              </label>
            )}
            <span className="sub">{rows.length} shown</span>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Name</th><th>Description</th><th>Tests</th><th>Rows</th><th>Owner</th><th>Health</th><th>Last run</th></tr>
              </thead>
              <tbody>
                {rows.map((n) => (
                  <tr key={n.unique_id} className="click" onClick={() => navigate(`/p/${projectId}/catalog/${encodeURIComponent(n.unique_id)}`)}>
                    <td style={{ minWidth: 220 }}>
                      <b className="mono">{n.source_name ? `${n.source_name}.` : ''}{n.label ?? n.name}</b>
                      <div className="row" style={{ gap: 4, marginTop: 2 }}>
                        {n.materialized && <span className="badge">{n.materialized}</span>}
                        {n.access === 'private' && <span className="badge b-warn">private</span>}
                        {n.contract_enforced && <span className="badge b-accent">contract</span>}
                        {n.version != null && <span className="badge">v{String(n.version)}</span>}
                        {n.certification && n.certification !== 'draft' && <CertBadge value={n.certification} />}
                        {!!n.sensitive_columns && <span className="badge b-bad" title="Columns tagged as sensitive">{n.sensitive_columns} sensitive</span>}
                      </div>
                    </td>
                    <td style={{ maxWidth: 380 }}>{n.description ? plainText(n.description, 200) : <span className="sub">No description</span>}</td>
                    <td>{n.resource_type === 'model' ? (n.test_count ? n.test_count : <span className="badge b-warn">none</span>) : '–'}</td>
                    <td>{n.row_count ?? '–'}</td>
                    <td>
                      {n.owner ?? n.group ?? <span className="sub">–</span>}
                      {(n.team || n.domain) && <div className="sub" style={{ fontSize: 12 }}>{[n.team, n.domain].filter(Boolean).join(' · ')}</div>}
                    </td>
                    <td><HealthBadge value={n.health} /></td>
                    <td>{['model', 'seed', 'snapshot', 'test'].includes(n.resource_type) ? <Status value={n.last_run?.status} /> : null}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {rows.length === 0 && <div className="empty">Nothing matches these filters.</div>}
          </div>
        </div>
      </ResizableGrid>
    </>
  )
}
