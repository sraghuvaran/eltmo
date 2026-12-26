import { Link } from 'react-router-dom'
import { qs } from '../api'
import { useApi } from './common'

interface Detail { status: string; own: string; upstream_only?: boolean; signals: { key: string; label: string; state: string; detail: string }[] }

const CARD: Record<string, string> = { failing: 'side-bad', warning: 'side-warn', healthy: 'side-ok' }

function Links({ title, uids, pathOf, onOpen }: { title: string; uids: string[]; pathOf: (uid: string) => string | undefined; onOpen: (path: string) => void }) {
  const names = uids.filter((u) => !/^(test|unit_test)\./.test(u))
  if (!names.length) return null
  return (
    <section>
      <h2>{title}</h2>
      {names.slice(0, 8).map((u) => {
        const path = pathOf(u)
        const label = u.split('.').slice(2).join('.') || u
        return path ? <button key={u} type="button" onClick={() => onOpen(path)}>{label}</button> : <span key={u}>{label}</span>
      })}
      {names.length > 8 && <small>and {names.length - 8} more</small>}
    </section>
  )
}

/** Beside the editor on a wide screen: whether the open model is healthy, what it reads, what reads it, and your branch. */
export default function ModelSide({ projectId, node, refreshKey, pathOf, onOpen, branch, changed }: {
  projectId: string
  node: { unique_id: string; name: string; parents: string[]; children: string[] } | null
  refreshKey: number
  pathOf: (uid: string) => string | undefined
  onOpen: (path: string) => void
  branch?: string
  changed: number
}) {
  const { data } = useApi<Detail>(node ? `/api/projects/${projectId}/entity-health/entity${qs({ uid: node.unique_id })}` : null, [refreshKey])
  const bad = data?.signals.filter((s) => s.state === 'fail' || s.state === 'warn') ?? []
  const good = data?.signals.find((s) => s.state === 'ok')
  return (
    <aside className="model-side" aria-label="About this model">
      {node && data && (
        <section className={CARD[data.upstream_only ? 'warning' : data.own] ?? ''}>
          <h2>{data.upstream_only ? 'Reads from a failing model' : data.own === 'healthy' ? 'Healthy' : data.own === 'failing' ? 'Failing' : data.own === 'warning' ? 'Has a warning' : 'Not checked yet'}</h2>
          {bad.length ? bad.map((s) => <p key={s.key}>{s.label}: {s.detail}</p>)
            : good ? <p>{good.label}: {good.detail}</p>
            : <p>Run it and its tests to see how it does.</p>}
          <Link to={`/p/${projectId}/catalog/${encodeURIComponent(node.unique_id)}`}>Open in Catalog</Link>
        </section>
      )}
      {node && <Links title="Reads from" uids={node.parents} pathOf={pathOf} onOpen={onOpen} />}
      {node && <Links title="Used by" uids={node.children} pathOf={pathOf} onOpen={onOpen} />}
      {branch && (
        <section>
          <h2>Your branch</h2>
          <p className="mono">{branch}</p>
          {changed ? <Link to={`/p/${projectId}/git`}>{changed} {changed === 1 ? 'file' : 'files'} changed</Link> : <p className="sub">No uncommitted changes</p>}
        </section>
      )}
    </aside>
  )
}
