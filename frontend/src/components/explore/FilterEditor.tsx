import { useEffect, useState } from 'react'
import { api } from '../../api'
import { complete, sayValue, word, type Fields, type Filter, type FilterValue } from './model'

const UNITS = ['day', 'week', 'month', 'quarter', 'year']

/** The form behind a filter: values to tick for a text, a period for a date, a limit for a metric. */
export default function FilterEditor({ base, fields, draft, onChange, onDone, onRemove }: {
  base: string; fields: Fields; draft: Filter; onChange: (f: Filter) => void; onDone: () => void; onRemove: () => void
}) {
  const metric = fields.isMetric(draft.field), time = !metric && fields.isTime(draft.field), pick = !metric && !time && (draft.op === 'is' || draft.op === 'is_not')
  const values = draft.values ?? []
  const [search, setSearch] = useState('')
  const [known, setKnown] = useState<{ values: FilterValue[]; more: boolean } | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    if (!pick) return
    let live = true
    const timer = setTimeout(async () => {
      try {
        const got = await api.get<{ values: FilterValue[]; more: boolean }>(`${base}/metrics/values?field=${encodeURIComponent(draft.field)}&search=${encodeURIComponent(search)}`)
        if (live) { setKnown(got); setError(null) }
      } catch (e) { if (live) setError((e as Error).message) }
    }, search ? 250 : 0)
    return () => { live = false; clearTimeout(timer) }
  }, [pick, base, draft.field, search])

  const setOp = (op: string) => {
    const kind = (o: string) => (['is', 'is_not'].includes(o) && !metric ? 'list' : ['last', 'this'].includes(o) ? 'period' : o === 'between' ? 'two' : ['empty', 'not_empty'].includes(o) ? 'none' : ['contains', 'not_contains', 'starts'].includes(o) ? 'text' : 'one')
    const next: Filter = { field: draft.field, op }
    if (kind(op) === kind(draft.op)) next.values = values
    else if (kind(op) !== 'period' && kind(op) !== 'none') next.values = time && kind(op) === 'two' ? ['', ''] : []
    if (kind(op) === 'period') { next.unit = draft.unit ?? 'month'; if (op === 'last') next.n = draft.n ?? 12 }
    onChange(next)
  }
  const setAt = (i: number, v: FilterValue) => { const n = [...values]; while (n.length < i) n.push(''); n[i] = v; onChange({ ...draft, values: n }) }
  const toggle = (v: FilterValue) => onChange({ ...draft, values: values.includes(v) ? values.filter((x) => x !== v) : [...values, v] })
  const ops = metric ? ['>', '>=', '<', '<=', '=', '!=', 'between'] : time ? ['last', 'this', 'between', 'from', 'before'] : ['is', 'is_not', 'contains', 'not_contains', 'starts', 'empty', 'not_empty', '>', '<']
  const shown = [...values.filter((v) => !search && !known?.values.includes(v)), ...(known?.values ?? [])]
  const typed = search.trim()
  const input = metric || ['>', '>=', '<', '<='].includes(draft.op) ? { type: 'number', step: 'any' } : time ? { type: 'date' } : { type: 'text' }
  const enter = (e: React.KeyboardEvent) => { if (e.key === 'Enter') { e.preventDefault(); onDone() } }

  return (
    <div className="xp-filter">
      <div className="spread"><b>{fields.full(draft.field)}</b><button className="link" onClick={onRemove}>Remove</button></div>
      <div className="row">
        <select aria-label="How to filter" value={draft.op} onChange={(e) => setOp(e.target.value)}>
          {(ops.includes(draft.op) ? ops : [draft.op, ...ops]).map((o) => <option key={o} value={o}>{o === 'last' ? 'in the last' : o === 'this' ? 'in this' : o === 'from' ? 'on or after' : word(o)}</option>)}
        </select>
        {draft.op === 'last' && <input aria-label="How many" type="number" min={1} max={1000} value={draft.n ?? ''} onChange={(e) => onChange({ ...draft, n: e.target.value ? Number(e.target.value) : undefined })} onKeyDown={enter} style={{ width: 72 }} />}
        {(draft.op === 'last' || draft.op === 'this') && <select aria-label="Unit" value={draft.unit} onChange={(e) => onChange({ ...draft, unit: e.target.value })}>{UNITS.map((u) => <option key={u} value={u}>{draft.op === 'last' && draft.n !== 1 ? `${u}s` : u}</option>)}</select>}
        {!pick && !['last', 'this', 'empty', 'not_empty'].includes(draft.op) && <input autoFocus aria-label={draft.op === 'between' ? 'From' : 'Value'} {...input} value={String(values[0] ?? '')} onChange={(e) => setAt(0, e.target.value)} onKeyDown={enter} />}
        {draft.op === 'between' && <><span className="sub">and</span><input aria-label="To" {...input} value={String(values[1] ?? '')} onChange={(e) => setAt(1, e.target.value)} onKeyDown={enter} /></>}
      </div>
      {draft.op === 'last' && <p className="hint">Counts the current {draft.unit}, and moves along with the date.</p>}
      {pick && (
        <>
          <input autoFocus={window.matchMedia('(hover: hover)').matches} aria-label="Search values" placeholder="Search values" value={search} onChange={(e) => setSearch(e.target.value)} />
          {error && <p className="hint">{error}</p>}
          <div className="xp-values">
            {shown.map((v) => <label key={String(v) + typeof v}><input type="checkbox" checked={values.includes(v)} onChange={() => toggle(v)} /> <span>{sayValue(v, { name: draft.field }, false)}</span></label>)}
            {typed && !shown.some((v) => String(v) === typed) && <button className="link" onClick={() => { toggle(typed); setSearch('') }}>Use “{typed}”</button>}
            {!known && !error && <span className="sub">Loading…</span>}
            {known && !shown.length && !typed && <span className="sub">This field has no values.</span>}
          </div>
          {known?.more && <p className="hint">There are more. Search to find them.</p>}
        </>
      )}
      <button className="primary" disabled={!complete(draft, fields)} onClick={onDone}>Apply</button>
    </div>
  )
}
