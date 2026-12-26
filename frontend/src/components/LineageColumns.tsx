import { Handle, Position, useUpdateNodeInternals } from '@xyflow/react'
import { useMemo, useRef, useState } from 'react'

export type Sens = { level: string; declared: boolean; derived: boolean }

export const COL_ROW_H = 20
export const COL_MAX_ROWS = 10
export const COL_SEARCH_MIN = 12
export const COL_HEADER_H = 34

/** Height the column list takes inside a node, so the layout can reserve it. */
export function columnsHeight(count: number) {
  if (count === 0) return 28
  return Math.min(count, COL_MAX_ROWS) * COL_ROW_H + (count > COL_SEARCH_MIN ? 30 : 0) + 8
}

/** The +/− button for a node header. */
export function ExpandButton({ open, onClick }: { open: boolean; onClick: () => void }) {
  return (
    <button
      className="lnode-toggle nodrag"
      title={open ? 'Hide columns' : 'Show columns'}
      aria-label={open ? 'Hide columns' : 'Show columns'}
      onClick={(e) => { e.stopPropagation(); onClick() }}
      onDoubleClick={(e) => e.stopPropagation()}
    >{open ? '−' : '+'}</button>
  )
}

/** Columns listed inside an expanded node: scrolls, searches when wide, and highlights a traced column. */
export function ColumnList({ nodeId, columns, loading, active, traced, sens, onPick }: {
  nodeId: string
  columns: string[] | undefined
  loading: boolean
  active: string | null              // the column the user clicked, if it is in this node
  traced: Set<string> | null          // columns of this node on the traced path
  sens?: Record<string, Sens>
  onPick: (col: string) => void
}) {
  const [q, setQ] = useState('')
  const update = useUpdateNodeInternals()
  const tick = useRef(0)
  const cols = columns ?? []
  const shown = useMemo(() => {
    const f = q.trim().toLowerCase()
    const list = f ? cols.filter((c) => c.includes(f)) : cols
    // Traced columns first, so they are visible without scrolling in a wide table.
    return traced && !f ? [...list.filter((c) => traced.has(c)), ...list.filter((c) => !traced.has(c))] : list
  }, [cols, q, traced])
  if (columns === undefined) return <div className="cols-note">{loading ? 'Loading columns…' : 'No column information'}</div>
  if (cols.length === 0) return <div className="cols-note">No column information</div>
  return (
    <div className="cols">
      {cols.length > COL_SEARCH_MIN && (
        <input className="cols-search nodrag nowheel" placeholder={`Search ${cols.length} columns…`} value={q}
          onChange={(e) => setQ(e.target.value)} onClick={(e) => e.stopPropagation()} onKeyDown={(e) => e.stopPropagation()} />
      )}
      <div className="cols-scroll nowheel nodrag" style={{ maxHeight: COL_MAX_ROWS * COL_ROW_H }}
        onScroll={() => { const t = ++tick.current; requestAnimationFrame(() => { if (t === tick.current) update(nodeId) }) }}>
        {shown.map((c) => {
          const cls = c === active ? 'hl' : traced?.has(c) ? 'tr' : traced ? 'dim' : ''
          return (
            <div key={c} className={`col ${cls}`} title="Trace this column" onClick={(e) => { e.stopPropagation(); onPick(c) }}>
              <Handle type="target" position={Position.Left} id={`${c}-in`} style={{ top: 'auto', opacity: 0 }} />
              <span className="cname">{c}</span>
              {sens?.[c] && (
                <span className={`sens ${sens[c].level}`} title={`${sens[c].level}${sens[c].declared ? ' (tagged here)' : sens[c].derived ? ': calculated from a sensitive column' : ': fed unchanged by a sensitive column'}`}>
                  {sens[c].declared ? '🔒' : sens[c].derived ? '◔' : '🔓'}
                </span>
              )}
              <Handle type="source" position={Position.Right} id={`${c}-out`} style={{ top: 'auto', opacity: 0 }} />
            </div>
          )
        })}
        {shown.length === 0 && <div className="cols-note">No match</div>}
      </div>
    </div>
  )
}
