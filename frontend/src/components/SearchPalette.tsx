import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import type { NodeSummary } from '../api'
import { TypeBadge, healthDot, useApi } from './common'

const PAGES: [string, string][] = [
  ['Home', 'overview'], ['Develop', 'develop'], ['Git', 'git'], ['Runs', 'jobs?tab=history'], ['Catalog', 'catalog'],
  ['Lineage', 'lineage'], ['Metrics & governance', 'governance'], ['Observability', 'observability'],
  ['Connections', 'connections'], ['Settings', 'settings'],
]

/** Cmd/Ctrl+K palette: jump to any model, source, metric or page. */
export default function SearchPalette({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const navigate = useNavigate()
  const { data } = useApi<{ nodes: NodeSummary[] }>(`/api/projects/${projectId}/catalog`)
  const [q, setQ] = useState('')
  const [active, setActive] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => input.current?.focus(), [])

  const results = useMemo(() => {
    const needle = q.toLowerCase().trim()
    const pages = PAGES.filter(([l]) => !needle || l.toLowerCase().includes(needle))
      .map(([label, path]) => ({ key: path, label, hint: 'page', desc: '', health: undefined as NodeSummary['health'], go: `/p/${projectId}/${path}` }))
    const nodes = (data?.nodes ?? [])
      .filter((n) => n.resource_type !== 'test')
      .filter((n) => needle && (n.name.toLowerCase().includes(needle) || (n.description ?? '').toLowerCase().includes(needle)))
      .sort((a, b) => Number(!a.name.toLowerCase().startsWith(needle)) - Number(!b.name.toLowerCase().startsWith(needle)))
      .slice(0, 12)
      .map((n) => ({ key: n.unique_id, label: (n.source_name ? `${n.source_name}.` : '') + n.name, hint: n.resource_type,
                     desc: n.description, health: n.health, go: `/p/${projectId}/catalog/${encodeURIComponent(n.unique_id)}` }))
    return [...nodes, ...pages.slice(0, needle ? 4 : 10)]
  }, [q, data, projectId])

  const go = (i: number) => {
    const r = results[i]
    if (r) { navigate(r.go); onClose() }
  }
  return (
    <div className="overlay" onClick={onClose}>
      <div className="palette" onClick={(e) => e.stopPropagation()}>
        <input
          ref={input}
          placeholder="Search models, sources, metrics or pages…"
          value={q}
          onChange={(e) => { setQ(e.target.value); setActive(0) }}
          onKeyDown={(e) => {
            if (e.key === 'Escape') onClose()
            if (e.key === 'ArrowDown') { e.preventDefault(); setActive((a) => Math.min(a + 1, results.length - 1)) }
            if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)) }
            if (e.key === 'Enter') go(active)
          }}
        />
        <div className="results">
          {results.map((r, i) => (
            <div key={r.key} className={i === active ? 'on' : ''} onMouseEnter={() => setActive(i)} onClick={() => go(i)}>
              {r.hint === 'page' ? <span className="badge">page</span> : <TypeBadge value={r.hint} />}
              <b>{r.label}</b>
              {r.health && <span className={healthDot(r.health)} title={r.health.upstream_only ? 'Upstream failing' : r.health.status} />}
              {r.desc ? <span className="sub ellipsis">{r.desc}</span> : null}
            </div>
          ))}
          {results.length === 0 && <div className="sub" style={{ padding: 12 }}>No matches.</div>}
        </div>
        <div className="hint" style={{ padding: '6px 12px' }}>↑↓ to move · Enter to open · Esc to close</div>
      </div>
    </div>
  )
}
