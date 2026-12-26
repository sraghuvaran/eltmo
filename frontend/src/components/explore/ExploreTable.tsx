import { useMemo } from 'react'
import { formatter, grid, keyOf, sayField, sayValue, type FieldRef, type Fields, type Result } from './model'

/** The answer as a table: a line per row field, a block of numbers per column field, totals worked out by MetricFlow. */
export default function ExploreTable({ result, fields, onSort, onPick }: {
  result: Result; fields: Fields; onSort?: (by: string) => void; onPick?: (field: FieldRef, value: unknown) => void // left out: only to read
}) {
  const { rows, columns, values, sort } = result.spec
  const g = useMemo(() => grid(result, fields), [result, fields])
  const n = rows.length
  const fmts = useMemo(() => values.map((m, j) => formatter(fields.metrics.get(m), [...result.rows.map((r) => r[n + j]), ...(result.cells ?? []).map((c) => c[n + columns.length + j])].some((v) => v !== null && Number(v) % 1 !== 0))), [result, fields, values, columns, n])
  const heads = g.heads
  const rowTotals = !!heads && values.length > 0 && result.spec.totals && !result.totals_off
  const arrow = (by: string) => (sort?.by === by ? (sort.desc ? ' ↓' : ' ↑') : '')
  const sorted = (by: string) => (sort?.by === by ? (sort.desc ? 'descending' : 'ascending') : undefined) as 'ascending' | 'descending' | undefined
  const time = (f: FieldRef) => fields.isTime(f.name)
  const metricHead = (m: string, key: string, sortable = true) => <th key={key} className="num" aria-sort={sortable ? sorted(m) : undefined}>{sortable && onSort ? <button className="link" onClick={() => onSort(m)} title={`Sort by ${fields.label(m)}`}>{fields.label(m)}{arrow(m)}</button> : fields.label(m)}</th>
  const pick = (f: FieldRef, v: unknown) => {
    const text = sayValue(v, f, time(f))
    return !onPick || result.masked.includes(keyOf(f)) || (time(f) && v === null) ? text : <button className="link xp-value" onClick={() => onPick(f, v)} title={time(f) ? `Look inside ${text}` : `Show only ${text}`}>{text}</button>
  }
  const two = !!heads && values.length > 1 // the column's value above, its metrics below
  return (
    <table className={'xp-table' + (n ? ' lined' : '')}>
      <thead>
        {heads && columns.map((c, level) => (
          <tr key={keyOf(c)}>
            {level === 0 && n > 0 && <th colSpan={n} rowSpan={columns.length} className="corner">{columns.map((x) => sayField(fields, x)).join(', ')} →</th>}
            {heads.map((h) => <th key={h.key} colSpan={Math.max(1, values.length)} className={values.length ? 'num top' : 'top'}>{pick(c, h.values[level])}</th>)}
            {rowTotals && level === 0 && <th colSpan={values.length} rowSpan={columns.length} className="num top sum">Total</th>}
          </tr>
        ))}
        {(n > 0 || !heads || two) && (
          <tr className="names">
            {rows.map((f) => <th key={keyOf(f)} aria-sort={sorted(keyOf(f))}>{onSort ? <button className="link" onClick={() => onSort(keyOf(f))} title={`Sort by ${sayField(fields, f)}`}>{sayField(fields, f)}{arrow(keyOf(f))}</button> : sayField(fields, f)}</th>)}
            {heads ? heads.flatMap((h) => (values.length ? values.map((m) => (two ? metricHead(m, h.key + m, false) : <th key={h.key} className="num" />)) : [<th key={h.key} />])) : values.map((m) => metricHead(m, m))}
            {rowTotals && values.map((m) => metricHead(m, `sum${m}`))}
          </tr>
        )}
      </thead>
      <tbody>
        {result.rows.map((row, i) => (
          <tr key={i}>
            {rows.map((f, j) => <td key={j}>{pick(f, row[j])}</td>)}
            {heads ? heads.flatMap((h) => { const c = g.cell(row, h); return values.length ? values.map((m, j) => <td key={h.key + m} className="num">{c ? fmts[j](c[j]) : ''}</td>) : [<td key={h.key}>{c ? '✓' : ''}</td>] }) : values.map((m, j) => <td key={m} className="num">{fmts[j](row[n + j])}</td>)}
            {rowTotals && values.map((m, j) => <td key={`sum${m}`} className="num sum">{fmts[j](row[n + j])}</td>)}
          </tr>
        ))}
      </tbody>
      {result.total && n > 0 && result.rows.length > 1 && (
        <tfoot><tr>
          <td colSpan={n}>Total{result.truncated ? ' (all rows)' : ''}</td>
          {heads ? heads.flatMap((h) => { const c = g.total(h); return values.map((m, j) => <td key={h.key + m} className="num">{c ? fmts[j](c[j]) : ''}</td>) }) : null}
          {(!heads || rowTotals) && values.map((m, j) => <td key={m} className="num">{fmts[j](result.total![j])}</td>)}
        </tr></tfoot>
      )}
    </table>
  )
}
