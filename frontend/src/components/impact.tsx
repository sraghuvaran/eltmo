import { Link } from 'react-router-dom'
import type { DataDiff, Impact } from '../api'
import { TypeBadge } from './common'
import { safeUrl } from './safeUrl'

const CHANGE: Record<string, string> = { added: 'b-ok', modified: 'b-info', removed: 'b-bad' }
const n = (v?: number | null) => (v === undefined || v === null ? '' : v.toLocaleString())

function NodeLink({ projectId, uid, name }: { projectId: string; uid: string; name: string }) {
  return <Link to={`/p/${projectId}/catalog/${encodeURIComponent(uid)}`} className="mono">{name}</Link>
}

/** What changed, what sits downstream of it, and what may break. */
export function ImpactView({ projectId, impact, linkNodes = true }: { projectId: string; impact: Impact; linkNodes?: boolean }) {
  const c = impact.counts
  const name = (uid: string, label: string) => (linkNodes ? <NodeLink projectId={projectId} uid={uid} name={label} /> : <span className="mono">{label}</span>)
  return (
    <div className="stack">
      {impact.note && <div className="notice">{impact.note}</div>}
      <div className="impact-stats">
        <div><b>{c.added}</b><span>added</span></div>
        <div><b>{c.modified}</b><span>modified</span></div>
        <div><b>{c.removed}</b><span>removed</span></div>
        <div><b>{c.downstream}</b><span>downstream</span></div>
        <div><b>{c.tests}</b><span>tests affected</span></div>
        <div><b>{c.exposures}</b><span>exposures</span></div>
        <div><b>{c.metrics}</b><span>metrics</span></div>
        {c.dashboards !== undefined && <div><b>{c.dashboards}</b><span>dashboards and reports</span></div>}
      </div>
      {impact.dashboards && impact.dashboards.length > 0 && (
        <div className={impact.dashboards.some((d) => d.severity === 'breaking') ? 'error' : 'notice'}>
          <b>Dashboards and reports that read changed models</b>
          <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>
            {impact.dashboards.map((d) => (
              <li key={d.id}>
                {d.url ? <a href={safeUrl(d.url)} target="_blank" rel="noreferrer">{d.name}</a> : d.name}
                {d.owner ? <span className="sub"> ({d.owner})</span> : null}
                {d.severity === 'breaking' ? <span className="badge b-bad" style={{ marginLeft: 6 }}>would break</span> : null}
                {' '}{d.reasons.length ? d.reasons.join('; ') : `reads ${d.models.join(', ')}`}
              </li>
            ))}
          </ul>
        </div>
      )}
      {impact.breaking.filter((b) => !/^(bi|report)\./.test(b.unique_id)).length > 0 && (
        <div className="error">
          <b>Possibly breaking</b>
          <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>
            {impact.breaking.filter((b) => !/^(bi|report)\./.test(b.unique_id)).map((b) => (
              <li key={b.unique_id + b.reason}><span className="mono">{b.name}</span>: {b.reason}, read by {b.readers.map((r) => r.split('.').pop()).join(', ')}</li>
            ))}
          </ul>
        </div>
      )}
      <div className="grid g2">
        <div className="panel" style={{ padding: 0 }}>
          <h3 style={{ padding: '12px 14px 0' }}>Changed ({impact.modified.length})</h3>
          {impact.modified.length === 0 ? <p className="sub" style={{ padding: '0 14px' }}>Nothing changed.</p> : (
            <table>
              <thead><tr><th>Node</th><th>Type</th><th>Change</th><th>Why</th></tr></thead>
              <tbody>
                {impact.modified.map((m) => (
                  <tr key={m.unique_id}>
                    <td>{m.change === 'removed' ? <span className="mono">{m.name}</span> : name(m.unique_id, m.name)}</td>
                    <td><TypeBadge value={m.resource_type} /></td>
                    <td><span className={`badge ${CHANGE[m.change ?? ''] ?? ''}`}>{m.change}</span></td>
                    <td className="sub">{m.reasons?.join(', ')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <div className="panel" style={{ padding: 0 }}>
          <h3 style={{ padding: '12px 14px 0' }}>Downstream ({impact.downstream.length})</h3>
          {impact.downstream.length === 0 ? <p className="sub" style={{ padding: '0 14px' }}>Nothing downstream besides tests.</p> : (
            <table>
              <thead><tr><th>Node</th><th>Type</th><th>Through</th></tr></thead>
              <tbody>
                {impact.downstream.map((d) => (
                  <tr key={d.unique_id}>
                    <td>{name(d.unique_id, d.name)}</td>
                    <td><TypeBadge value={d.resource_type} /></td>
                    <td className="mono sub">{d.via?.split('.').pop()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  )
}

/** Rows of each changed model in production compared with the pull request's build. */
export function DataDiffView({ diffs }: { diffs: DataDiff[] }) {
  if (!diffs.length) return <p className="sub">No changed models to compare.</p>
  return (
    <table>
      <thead><tr><th>Model</th><th>Rows: production → PR</th><th>Added</th><th>Removed</th><th>Changed</th><th>Columns</th></tr></thead>
      <tbody>
        {diffs.map((d) => (
          <tr key={d.unique_id}>
            <td><span className="mono">{d.name}</span>{d.key && <div className="hint">key {d.key}</div>}</td>
            {d.error || d.skipped ? (
              <td colSpan={5} className="sub">{d.error ?? d.note}</td>
            ) : (
              <>
                <td className="mono">{n(d.base_rows)} → {n(d.head_rows)}{d.base_rows !== undefined && d.head_rows !== undefined && d.base_rows !== d.head_rows && (
                  <span className={`badge ${d.head_rows! > d.base_rows! ? 'b-ok' : 'b-warn'}`} style={{ marginLeft: 6 }}>{d.head_rows! > d.base_rows! ? '+' : ''}{(d.head_rows! - d.base_rows!).toLocaleString()}</span>
                )}</td>
                <td className="mono">{n(d.added)}</td>
                <td className="mono">{n(d.removed)}</td>
                <td className="mono">{n(d.changed)}</td>
                <td>
                  {d.columns_added?.map((col) => <span key={'+' + col} className="badge b-ok" style={{ marginRight: 4 }}>+{col}</span>)}
                  {d.columns_removed?.map((col) => <span key={'-' + col} className="badge b-bad" style={{ marginRight: 4 }}>−{col}</span>)}
                  {d.changed_by_column && Object.entries(d.changed_by_column).map(([col, v]) => (
                    <span key={col} className="badge b-info" style={{ marginRight: 4 }}>{col}: {v.toLocaleString()}</span>
                  ))}
                  {!d.columns_added?.length && !d.columns_removed?.length && !Object.keys(d.changed_by_column ?? {}).length && <span className="sub">{d.note ?? 'no differences'}</span>}
                </td>
              </>
            )}
          </tr>
        ))}
      </tbody>
    </table>
  )
}
