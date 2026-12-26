import { useState } from 'react'
import { Link } from 'react-router-dom'
import { qs } from '../api'
import { ErrorBox, HealthBadge, TypeBadge, healthDot, useApi } from './common'

interface Signal { key: string; label: string; state: 'ok' | 'warn' | 'fail' | 'none'; detail: string; items?: { text: string; node?: string; contract?: string }[] }
interface Ref { unique_id: string; name: string; resource_type: string; distance: number; status?: string }
interface Detail {
  unique_id: string; name: string; resource_type: string; status: string; own: string; reason: string; upstream_only?: boolean
  signals: Signal[]; upstream: { failing: Ref[]; warning: Ref[] }; downstream: Ref[]; downstream_total: number
  history: { day: string; status: string }[]
}
interface Summary {
  built: boolean; environment: string; total: number; counts: Record<string, number>
  by_type: Record<string, Record<string, number>>
  entities: { unique_id: string; name: string; resource_type: string; status: string; reason: string; upstream_only?: boolean }[]
  history: { day: string; healthy?: number; warning?: number; failing?: number; unknown?: number }[]
}

const MARK: Record<string, string> = { ok: '✓', warn: '!', fail: '✕', none: '–' }
const TONE: Record<string, string> = { ok: 'var(--ok)', warn: 'var(--warn)', fail: 'var(--bad)', none: 'var(--muted)' }
const LABEL: Record<string, string> = { dlt_pipeline: 'dlt pipeline', bi_dashboard: 'dashboard', exposure: 'exposure' }

export const healthTarget = (projectId: string, e: { unique_id: string; resource_type: string }) =>
  e.resource_type === 'dlt_pipeline' ? `/p/${projectId}/ingest`
    : e.resource_type === 'bi_dashboard' ? `/p/${projectId}/dashboards`
    : `/p/${projectId}/catalog/${encodeURIComponent(e.unique_id)}`

function Timeline({ days }: { days: { day: string; status: string }[] }) {
  if (!days.length) return <span className="sub">History starts tomorrow: a snapshot is kept once a day.</span>
  return <div className="htimeline">{days.map((d) => <span key={d.day} className={d.status} title={`${d.day}: ${d.status}`} />)}</div>
}

/** The health of one entity: why it has its status, what feeds it, and what it feeds. */
export function EntityHealthPanel({ projectId, uid }: { projectId: string; uid: string }) {
  const { data, error } = useApi<Detail>(`/api/projects/${projectId}/entity-health/entity${qs({ uid })}`, [uid])
  if (error) return <ErrorBox error={error} />
  if (!data) return null
  const bad = data.upstream.failing, warn = data.upstream.warning
  return (
    <div className="panel">
      <div className="row" style={{ marginBottom: 8 }}>
        <HealthBadge value={data} />
        <span className="sub">{data.reason || (data.status === 'unknown' ? 'Nothing has run for this yet.' : 'Everything that is checked passes.')}</span>
      </div>
      {data.signals.length === 0 && <p className="hint">Nothing is checked on this entity itself. Its status follows what it reads.</p>}
      {data.signals.map((s) => (
        <div key={s.key} className="hsignal">
          <b style={{ color: TONE[s.state] }}>{MARK[s.state]}</b><span>{s.label}</span>
          <div className="sub">
            {s.items?.length ? <ul>{s.items.map((i) => <li key={i.text}>{i.text}</li>)}</ul> : s.detail}
            {[...new Set(s.items?.flatMap((i) => i.contract ?? []))].map((c) => <div key={c}><Link to={`/p/${projectId}/contracts/${encodeURIComponent(c)}`}>Open the contract {c}</Link></div>)}
          </div>
        </div>
      ))}
      {(bad.length > 0 || warn.length > 0) && (
        <>
          <h3 style={{ marginTop: 16 }}>Upstream problems</h3>
          {[...bad.map((r) => ['failing', r] as const), ...warn.map((r) => ['warning', r] as const)].map(([st, r]) => (
            <div key={r.unique_id} className="row" style={{ padding: '3px 0' }}>
              <span className={healthDot({ status: st })} /> <Link to={healthTarget(projectId, r)}><b>{r.name}</b></Link>
              <span className="sub">{r.distance === 1 ? 'reads directly' : `${r.distance} steps upstream`}</span>
            </div>
          ))}
        </>
      )}
      {data.downstream_total > 0 && (
        <>
          <h3 style={{ marginTop: 16 }}>All downstream ({data.downstream_total})</h3>
          <p className="hint" style={{ margin: '0 0 6px' }}>
            {data.status === 'failing' ? 'These read it and may serve bad data until it is fixed.' : 'What reads it, directly or through another table.'}
          </p>
          <div className="row" style={{ gap: 6 }}>
            {data.downstream.slice(0, 20).map((d) => (
              <Link key={d.unique_id} to={healthTarget(projectId, d)} className="badge" title={`${LABEL[d.resource_type] ?? d.resource_type}, ${d.status}`}>
                <span className={healthDot({ status: d.status ?? '' })} /> {d.name}
              </Link>
            ))}
            {data.downstream_total > 20 && <span className="sub">and {data.downstream_total - 20} more</span>}
          </div>
        </>
      )}
      <h3 style={{ marginTop: 16 }}>Last 30 days</h3>
      <Timeline days={data.history} />
    </div>
  )
}

/** Every entity's health in one list, with the counts and a trend. */
export function EntityHealthOverview({ projectId }: { projectId: string }) {
  const { data, error } = useApi<Summary>(`/api/projects/${projectId}/entity-health`)
  const [filter, setFilter] = useState<string>('problems')
  const [type, setType] = useState('')
  if (!data) return <ErrorBox error={error} />
  if (!data.built) return <p className="hint">Build the project once so Eltmo has a manifest to check.</p>
  const rows = data.entities.filter((e) => (type ? e.resource_type === type : true)
    && (filter === 'problems' ? ['failing', 'warning'].includes(e.status) : filter === 'all' ? true : e.status === filter))
  return (
    <>
      <div className="grid g4" style={{ marginBottom: 16 }}>
        {(['failing', 'warning', 'healthy', 'unknown'] as const).map((s) => (
          <button key={s} className={'panel stat' + (filter === s ? ' on' : '')} style={{ textAlign: 'left' }} onClick={() => setFilter(filter === s ? 'problems' : s)}>
            <div className="v"><span className={healthDot({ status: s })} /> {data.counts[s] ?? 0}</div>
            <div className="l">{s[0].toUpperCase() + s.slice(1)} in {data.environment}</div>
          </button>
        ))}
      </div>
      <div className="toolbar">
        <select value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="problems">Failing and warning</option><option value="all">Everything</option>
          {['failing', 'warning', 'healthy', 'unknown'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">All types</option>
          {Object.keys(data.by_type).map((t) => <option key={t} value={t}>{LABEL[t] ?? t}</option>)}
        </select>
        <span className="sub">{rows.length} of {data.total}</span>
      </div>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Entity</th><th>Type</th><th>Health</th><th>Why</th></tr></thead>
          <tbody>
            {rows.map((e) => (
              <tr key={e.unique_id}>
                <td><Link to={healthTarget(projectId, e)}><b>{e.name}</b></Link></td>
                <td><TypeBadge value={LABEL[e.resource_type] ?? e.resource_type} /></td>
                <td><HealthBadge value={e} /></td>
                <td className="sub">{e.reason || '–'}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows.length === 0 && <div className="empty">{filter === 'problems' ? 'No entity is failing or warning.' : 'Nothing matches.'}</div>}
      </div>
      {data.history.length > 1 && (
        <p className="hint">Failing per day: {data.history.map((h) => `${h.day.slice(5)} ${h.failing ?? 0}`).join(' · ')}</p>
      )}
    </>
  )
}
