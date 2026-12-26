// What the Explore page knows: the description a person puts together (the server turns it into a query), which fields
// go together, and how values read.

import type { BusinessTerm } from '../Terms'

export interface Metric { name: string; label: string; description: string; type: string; dimensions: string[]; time_grain: string | null; additive: boolean; format: string | null }
export interface Dimension { name: string; type: 'time' | 'categorical'; grain: string | null; label: string | null; description: string | null }
export interface FieldRef { name: string; grain?: string | null }
export type FilterValue = string | number | boolean | null
export interface Filter { field: string; op: string; values?: FilterValue[]; n?: number; unit?: string }
export interface Spec {
  rows: FieldRef[]; columns: FieldRef[]; values: string[]; filters: Filter[]
  sort: { by: string; desc: boolean } | null; limit: number; totals: boolean; chart: { type?: ChartType; together?: boolean }
}
export type ChartType = 'line' | 'area' | 'column' | 'stacked' | 'bar' | 'none'
export type Shelf = 'rows' | 'columns' | 'values' | 'filters'
export interface Saved { id: number; name: string; created_by: string | null; spec: Spec | null; problem?: string }
export interface Catalog {
  available: boolean; problem: string | null; environment: string; reports: boolean; grains: string[]
  metrics: Metric[]; dimensions: Dimension[]; explorations: Saved[]
  saved_queries: { name: string; label: string; description: string; spec: Spec | null; problem?: string }[]
  terms?: Record<string, BusinessTerm[]>
}
export interface Result {
  spec: Spec; rows: unknown[][]; truncated: boolean; sql: string; cells: unknown[][] | null; cells_truncated: boolean
  column_totals: unknown[][] | null; total: unknown[] | null; totals_off: boolean; masked: string[]
  periods: ([string | null, string | null] | null)[]; elapsed: number
}

export const TIME = 'metric_time'
export const EMPTY: Spec = { rows: [], columns: [], values: [], filters: [], sort: null, limit: 500, totals: true, chart: {} }
export const keyOf = (f: FieldRef) => (f.grain ? `${f.name}__${f.grain}` : f.name)
export const runnable = (s: Spec) => s.values.length > 0 || [...s.rows, ...s.columns].some((f) => f.name !== TIME)
const pretty = (name: string) => { const t = (name.split('__').pop() || name).replace(/_/g, ' ').trim(); return t ? t[0].toUpperCase() + t.slice(1) : name }
const GRAINS = ['hour', 'day', 'week', 'month', 'quarter', 'year']

/** The fields of one environment, by name. */
export class Fields {
  metrics: Map<string, Metric>
  dims: Map<string, Dimension>
  cat: Catalog
  constructor(cat: Catalog) {
    this.cat = cat
    this.metrics = new Map(cat.metrics.map((m) => [m.name.toLowerCase(), m]))
    this.dims = new Map(cat.dimensions.map((d) => [d.name.toLowerCase(), d]))
  }
  isMetric(name: string) { return this.metrics.has(name) }
  isTime(name: string) { return name === TIME || this.dims.get(name)?.type === 'time' }
  label(name: string) { return name === TIME ? 'Date' : this.metrics.get(name)?.label ?? this.dims.get(name)?.label ?? pretty(name) }
  /** What the glossary says about a field. A field reached through other tables has the words of its own table. */
  terms(name: string): BusinessTerm[] {
    const all = this.cat.terms ?? {}, wanted = [name, name.split('__').slice(-2).join('__')]
    return Object.entries(all).find(([k]) => wanted.includes(k.toLowerCase()))?.[1] ?? []
  }
  known(name: string) { return name === TIME || this.metrics.has(name) || this.dims.has(name) }
  /** What a field belongs to: order__customer__region is a field of Customer. */
  group(name: string) { return pretty(name.split('__').slice(0, -1).pop() ?? '') }
  /** Its name, with what it belongs to when another field reads the same. */
  full(name: string) {
    const label = this.label(name)
    return name !== TIME && !this.isMetric(name) && [...this.dims.keys()].some((d) => d !== name && this.label(d) === label) ? `${this.group(name)} ${label.toLowerCase()}` : label
  }
  /** The steps a date can be shown in: no finer than the data. */
  grains(name: string, values: string[]) {
    const own = name === TIME ? values.map((v) => this.metrics.get(v)?.time_grain ?? 'day') : [this.dims.get(name)?.grain ?? 'day']
    return GRAINS.slice(Math.max(0, ...(own.length ? own : ['day']).map((g) => GRAINS.indexOf(g))))
  }
  /** Why a field cannot join what is already there; null when it can. */
  clash(name: string, spec: Spec): string | null {
    const dims = [...new Set([...spec.rows, ...spec.columns].map((f) => f.name).concat(spec.filters.map((f) => f.field)))].filter((d) => d !== TIME && this.dims.has(d))
    const metrics = [...new Set([...spec.values, ...spec.filters.map((f) => f.field)])].filter((m) => this.metrics.has(m))
    const metric = this.metrics.get(name)
    if (metric) {
      const other = dims.find((d) => !metric.dimensions.some((x) => x.toLowerCase() === d))
      return other ? `${metric.label} cannot be split by ${this.full(other).toLowerCase()}` : null
    }
    if (name === TIME) return null
    const splits = (m: Metric, d: string) => m.dimensions.some((x) => x.toLowerCase() === d)
    const other = metrics.find((m) => !splits(this.metrics.get(m)!, name))
    if (other) return `${this.label(other)} cannot be split by ${this.full(name).toLowerCase()}`
    // without a metric, fields go together when some metric knows them all
    if (!metrics.length && dims.length && !this.cat.metrics.some((m) => [...dims, name].every((d) => splits(m, d)))) return `${this.full(name)} and ${this.full(dims[0]).toLowerCase()} are not connected in the semantic model`
    return null
  }
}

// ---- changing the description ---------------------------------------------------------------------------------

/** Put a field on a shelf at a place. A metric is always a value, and a field is never one, wherever it is dropped. */
export function place(s: Spec, fields: Fields, name: string, shelf: Exclude<Shelf, 'filters'>, at?: number, grain?: string | null): Spec {
  if (fields.isMetric(name)) {
    const to = shelf === 'values' ? at : undefined
    const from = s.values.indexOf(name), rest = s.values.filter((v) => v !== name)
    let i = to ?? (from >= 0 ? from : rest.length)
    if (to !== undefined && from >= 0 && from < to) i--
    // a date is never finer than the coarsest metric beside it
    const values = [...rest.slice(0, i), name, ...rest.slice(i)]
    const fit = (f: FieldRef) => { if (f.name !== TIME) return f; const g = fields.grains(TIME, values); return f.grain && g.includes(f.grain) ? f : { ...f, grain: g[0] } }
    return { ...s, values, rows: s.rows.map(fit), columns: s.columns.map(fit) }
  }
  const to = shelf === 'values' ? 'rows' : shelf
  let ref: FieldRef = { name }
  if (fields.isTime(name)) {
    const all = fields.grains(name, s.values), used = [...s.rows, ...s.columns].filter((f) => f.name === name).map((f) => f.grain)
    ref = { name, grain: grain ?? [all.includes('month') ? 'month' : all[0], ...all].find((g) => !used.includes(g)) ?? all[0] }
  }
  const key = keyOf(ref)
  const before = s[to].findIndex((f) => keyOf(f) === key)
  const rows = s.rows.filter((f) => keyOf(f) !== key), columns = s.columns.filter((f) => keyOf(f) !== key)
  const list = to === 'rows' ? rows : columns
  let i = shelf === 'values' ? list.length : at ?? list.length
  if (before >= 0 && before < i && at !== undefined) i--
  list.splice(i, 0, ref)
  return { ...s, rows, columns }
}

export function without(s: Spec, shelf: Shelf, i: number): Spec {
  const next = { ...s, [shelf]: (s[shelf] as unknown[]).filter((_, j) => j !== i) } as Spec
  if (next.sort && ![...next.rows.map(keyOf), ...next.values].includes(next.sort.by)) next.sort = null
  return next
}

// ---- how things read --------------------------------------------------------------------------------------------

const MONEY: Record<string, string> = { usd: 'USD', eur: 'EUR', gbp: 'GBP', inr: 'INR', cad: 'CAD', aud: 'AUD', jpy: 'JPY', chf: 'CHF' }
export type Fmt = (v: unknown, short?: boolean) => string
/** A metric's own format (usd0, pct1, num2 as in reports), else a plain number. `cents`: always two decimals, so that a column of them lines up. */
export function formatter(m?: Metric, cents = false): Fmt {
  const f = /^([a-z]{3})(\d)?k?$/.exec(m?.format?.toLowerCase() ?? '')
  const digits = f?.[2] === undefined ? undefined : +f[2]
  const base: Intl.NumberFormatOptions = f?.[1] === 'pct' ? { style: 'percent' } : f && MONEY[f[1]] ? { style: 'currency', currency: MONEY[f[1]] } : {}
  const long = new Intl.NumberFormat(undefined, { ...base, ...(digits !== undefined ? { minimumFractionDigits: digits, maximumFractionDigits: digits } : { minimumFractionDigits: cents ? 2 : 0, maximumFractionDigits: 2 }) })
  const small = new Intl.NumberFormat(undefined, { ...base, notation: 'compact', minimumFractionDigits: 0, maximumFractionDigits: 1 })
  return (v, short) => {
    if (v === null || v === undefined || v === '') return '–'
    const n = typeof v === 'number' ? v : Number(v)
    if (Number.isNaN(n)) return String(v)
    return short && Math.abs(n) >= 1000 ? small.format(n) : long.format(n)
  }
}

const day = (v: unknown) => new Date(`${String(v).slice(0, 10)}T00:00:00Z`)
const say = (d: Date, o: Intl.DateTimeFormatOptions) => d.toLocaleDateString(undefined, { timeZone: 'UTC', ...o })
export const sayDay = (v: unknown) => say(day(v), { day: 'numeric', month: 'short', year: 'numeric' })
/** A value of a field, as people say it: Mar 2026, Q1 2026, Yes. */
export function sayValue(v: unknown, f: FieldRef, isTime: boolean): string {
  if (v === null || v === undefined || v === '') return '(empty)'
  if (typeof v === 'boolean') return v ? 'Yes' : 'No'
  if (!isTime || !/^\d{4}-\d\d-\d\d/.test(String(v))) return String(v)
  const d = day(v)
  if (f.grain === 'year') return String(d.getUTCFullYear())
  if (f.grain === 'quarter') return `Q${Math.floor(d.getUTCMonth() / 3) + 1} ${d.getUTCFullYear()}`
  if (f.grain === 'month') return say(d, { month: 'short', year: 'numeric' })
  if (f.grain === 'hour') return `${say(d, { day: 'numeric', month: 'short' })} ${String(v).slice(11, 16)}`
  return sayDay(v)
}
export const sayField = (fields: Fields, f: FieldRef) => (f.grain ? `${fields.full(f.name)} per ${f.grain}` : fields.full(f.name))

/** The days one value of a date covers. */
export function daysOf(v: unknown, grain: string): [string, string] {
  const d = day(v), end = new Date(d)
  if (grain === 'week') end.setUTCDate(d.getUTCDate() + 6)
  else if (grain === 'month') end.setUTCMonth(d.getUTCMonth() + 1, 0)
  else if (grain === 'quarter') end.setUTCMonth(d.getUTCMonth() + 3, 0)
  else if (grain === 'year') end.setUTCMonth(12, 0)
  return [d.toISOString().slice(0, 10), end.toISOString().slice(0, 10)]
}

const WORDS: Record<string, string> = { is: 'is', is_not: 'is not', contains: 'contains', not_contains: 'does not contain', starts: 'starts with', empty: 'is empty', not_empty: 'is not empty', from: 'from', before: 'before', between: 'between', '>': 'more than', '>=': 'at least', '<': 'less than', '<=': 'at most', '=': 'is', '!=': 'is not' }
export const word = (op: string) => WORDS[op] ?? op
export function sayFilter(f: Filter, fields: Fields): string {
  const values = f.values ?? [], label = fields.full(f.field)
  if (f.op === 'last') return `${label}: last ${f.n === 1 ? f.unit : `${f.n} ${f.unit}s`}`
  if (f.op === 'this') return `${label}: this ${f.unit}`
  if (f.op === 'empty' || f.op === 'not_empty') return `${label} ${word(f.op)}`
  if (fields.isTime(f.field)) return f.op === 'between' ? `${label}: ${sayDay(values[0])} – ${sayDay(values[1])}` : `${label} ${word(f.op)} ${sayDay(values[0])}`
  if (fields.isMetric(f.field)) { const fmt = formatter(fields.metrics.get(f.field)); return `${label} ${word(f.op)} ${values.map((v) => fmt(v)).join(' and ')}` }
  const said = values.map((v) => sayValue(v, { name: f.field }, false))
  return `${label} ${word(f.op)} ${said.length > 3 ? `${said.slice(0, 2).join(', ')} and ${said.length - 2} more` : said.join(', ')}`
}
export function complete(f: Filter, fields: Fields): boolean {
  const v = f.values ?? []
  if (['empty', 'not_empty', 'this'].includes(f.op)) return true
  if (f.op === 'last') return !!f.unit && Number.isInteger(f.n) && f.n! >= 1 && f.n! <= 1000
  if (f.op === 'between') return v.length === 2 && v.every((x) => x !== '' && x !== null)
  if (['is', 'is_not'].includes(f.op) && !fields.isMetric(f.field)) return v.length > 0
  return v.length > 0 && v[0] !== '' && v[0] !== null
}
export const newFilter = (name: string, fields: Fields): Filter => (fields.isMetric(name) ? { field: name, op: '>', values: [] } : fields.isTime(name) ? { field: name, op: 'last', n: 12, unit: fields.grains(name, []).includes('month') ? 'month' : 'year' } : { field: name, op: 'is', values: [] })

// ---- the table: rows, and with columns one block of values per column ----------------------------------------------

export interface Head { key: string; values: unknown[] }
export interface Grid { heads: Head[] | null; hidden: number; cell: (row: unknown[], head: Head) => unknown[] | undefined; total: (head: Head) => unknown[] | undefined }
const MAX_HEADS = 60
const id = (v: unknown[]) => JSON.stringify(v)

export function grid(r: Result, fields: Fields): Grid {
  const { rows, columns, values } = r.spec
  if (!r.cells || !columns.length) return { heads: null, hidden: 0, cell: () => undefined, total: () => undefined }
  const n = rows.length, m = columns.length
  const cells = new Map<string, unknown[]>(), heads = new Map<string, { head: Head; weight: number }>(), shown = new Set(r.rows.map((x) => id(x.slice(0, n))))
  for (const c of r.cells) {
    if (!shown.has(id(c.slice(0, n)))) continue
    const at = c.slice(n, n + m), key = id(at)
    cells.set(id(c.slice(0, n + m)), c.slice(n + m))
    const h = heads.get(key) ?? { head: { key, values: at }, weight: 0 }
    h.weight += Math.abs(Number(c[n + m]) || 0)
    heads.set(key, h)
  }
  const compare = (a: unknown, b: unknown) => (a === b ? 0 : a === null ? 1 : b === null ? -1 : typeof a === 'number' && typeof b === 'number' ? a - b : String(a) < String(b) ? -1 : 1)
  const byTime = columns.every((c) => fields.isTime(c.name))
  const all = [...heads.values()].sort((a, b) => {
    if (!byTime && m === 1 && values.length) return b.weight - a.weight || compare(a.head.values[0], b.head.values[0])
    for (let i = 0; i < m; i++) { const d = compare(a.head.values[i], b.head.values[i]); if (d) return d }
    return 0
  })
  const totals = new Map((r.column_totals ?? []).map((t) => [id(t.slice(0, m)), t.slice(m)]))
  // too many dates: the latest are the ones to see
  const kept = byTime ? all.slice(-MAX_HEADS) : all.slice(0, MAX_HEADS)
  return { heads: kept.map((h) => h.head), hidden: all.length - kept.length, cell: (row, h) => cells.get(id([...row.slice(0, n), ...h.values])), total: (h) => totals.get(h.key) }
}

/** The table as a file for a spreadsheet; a cell that looks like a formula is made harmless. */
export function toCsv(r: Result, fields: Fields): string {
  const { rows, columns, values } = r.spec
  const cell = (v: unknown) => {
    let t = v === null || v === undefined ? '' : String(v).replace(/T00:00:00$/, '')
    if (typeof v === 'string' && /^[=+\-@\t\r]/.test(t)) t = `'${t}`
    return /[",\n\r]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t
  }
  const g = grid(r, fields), label = (m: string) => fields.label(m)
  const head = rows.map((f) => sayField(fields, f))
  const body = r.rows.map((row) => row.slice(0, rows.length))
  if (!g.heads) return [[...head, ...values.map(label)], ...r.rows].map((l) => l.map(cell).join(',')).join('\r\n')
  const names = g.heads.map((h) => h.values.map((v, i) => sayValue(v, columns[i], fields.isTime(columns[i].name))).join(' / '))
  return [[...head, ...names.flatMap((n) => values.length > 1 ? values.map((m) => `${n} ${label(m)}`) : [n])],
    ...r.rows.map((row, i) => [...body[i], ...g.heads!.flatMap((h) => { const c = g.cell(row, h); return values.length ? values.map((_, j) => c?.[j]) : [c ? 'x' : ''] })])].map((l) => l.map(cell).join(',')).join('\r\n')
}

// ---- the chart: the first field runs along the axis, the others split it ----------------------------------------------

export interface Plot { x: string[]; time: boolean; series: { name: string; values: (number | null)[] }[]; cut: string | null }
export const MAX_SERIES = 8
export function plots(r: Result, fields: Fields): { metric: string; plot: Plot }[] {
  const { rows, columns, values } = r.spec
  const dims = [...rows, ...columns]
  if (!dims.length || !values.length) return []
  const [first, ...rest] = dims, time = fields.isTime(first.name)
  let data = r.rows
  if (r.cells && columns.length) {
    const order = new Map(r.rows.map((row, i) => [id(row.slice(0, rows.length)), i]))
    data = r.cells.filter((c) => order.has(id(c.slice(0, rows.length)))).sort((a, b) => order.get(id(a.slice(0, rows.length)))! - order.get(id(b.slice(0, rows.length)))!)
  }
  const said = (v: unknown, f: FieldRef) => sayValue(v, f, fields.isTime(f.name))
  let xs = [...new Set(data.map((d) => id([d[0]])))]
  if (time) xs = xs.filter((x) => x !== '[null]').sort()
  const most = time ? 400 : 40, total = xs.length
  if (xs.length > most) xs = time ? xs.slice(-most) : xs.slice(0, most)
  const at = new Map(xs.map((x, i) => [x, i]))
  const split = (d: unknown[]) => rest.map((f, i) => said(d[i + 1], f)).join(' · ')
  // Dates keep their own order; anything else goes by size in the first metric, so a color means the same in every chart
  const splitTime = rest.length > 0 && rest.every((f) => fields.isTime(f.name))
  const rank = new Map<string, number>()
  if (rest.length) {
    if (splitTime) [...new Map(data.map((d) => [id(d.slice(1, dims.length)), split(d)]))].sort((a, b) => (a[0] < b[0] ? -1 : 1)).forEach(([, name], i) => rank.set(name, i))
    else for (const d of data) if (at.has(id([d[0]]))) rank.set(split(d), (rank.get(split(d)) ?? 0) - Math.abs(Number(d[dims.length]) || 0))
  }
  return values.map((metric, k) => {
    const found = new Map<string, { values: (number | null)[] }>()
    for (const d of data) {
      const i = at.get(id([d[0]]))
      if (i === undefined) continue
      const name = rest.length ? split(d) : fields.label(metric), v = d[dims.length + k]
      const s = found.get(name) ?? { values: xs.map(() => null) }
      if (v !== null && v !== undefined && !Number.isNaN(Number(v))) s.values[i] = Number(v)
      found.set(name, s)
    }
    const ranked = [...found.entries()].sort((a, b) => (rank.get(a[0]) ?? 0) - (rank.get(b[0]) ?? 0))
    const kept = splitTime ? ranked.slice(-MAX_SERIES) : ranked.slice(0, MAX_SERIES)
    const cuts = [ranked.length > MAX_SERIES ? `the ${MAX_SERIES} ${splitTime ? 'latest' : 'biggest'} of ${ranked.length} lines or colors` : '', xs.length < total ? (time ? `the latest ${xs.length} of ${total} dates` : `the first ${xs.length} of ${total}`) : ''].filter(Boolean)
    return { metric, plot: { x: xs.map((x) => said(JSON.parse(x)[0], first)), time, series: kept.map(([name, s]) => ({ name, values: s.values })), cut: cuts.length ? `The chart shows ${cuts.join(' and ')}. The table has the rest.` : null } }
  })
}
/** Several metrics fit on one axis when they are the same kind of number and of a similar size. */
export function belongTogether(list: { metric: string; plot: Plot }[], fields: Fields): boolean {
  const tops = list.map((p) => Math.max(0, ...p.plot.series.flatMap((s) => s.values.map((v) => Math.abs(v ?? 0)))))
  return new Set(list.map((p) => fields.metrics.get(p.metric)?.format ?? '')).size === 1 && Math.max(...tops) <= 10 * Math.max(Math.min(...tops), 1e-9)
}
