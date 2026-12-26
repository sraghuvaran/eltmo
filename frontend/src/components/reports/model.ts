// What the report builder knows about Evidence's blocks: names, which settings hold the data, and how one chart type
// becomes another. The settings themselves come from the server (backend/app/report_tags.json).

export type Attrs = Record<string, unknown>
export interface Part { tag: string; attrs: Attrs }
export interface Block {
  kind: 'tag' | 'text' | 'sql' | 'raw'; tag?: string; attrs?: Attrs | null; parts?: Part[]; body?: string
  text?: string; name?: string; names?: string[]; children?: Block[]
}
export type Path = number[]
export interface Outline { rev: string; text: string; settings: Attrs; blocks: Block[] }

export interface Shape { kind: string; options?: unknown[] | number; fields?: Field[]; of?: Shape; any?: Shape[]; length?: number }
export interface Field extends Shape { name: string; help?: string; required?: boolean }
export interface Attribute extends Field { use?: string; multiple?: boolean; suggested?: boolean; default?: unknown; group: string }
export interface Tag {
  category: string; help: string; keywords: string[]; children?: string[] | null; parents?: string[]; body?: string; input?: boolean
  hidden?: boolean; attributes: Attribute[]; example?: string
  sources?: { requires: string[]; forbids?: string[] }[]
}
export interface Catalog { lists: unknown[][]; tags: Record<string, Tag> }

export interface Metric { name: string; label: string; description: string; dimensions: string[]; time_grain: string | null; additive: boolean }
export interface Fields { metrics: Metric[]; dimensions: Record<string, { name: string; type: 'time' | 'categorical' }>; problem: string | null; models: string[] }
export interface Choice { name: string; label: string; time: boolean; number: boolean }

export const METRICS = 'semantic.metrics'
export const LAYOUT = ['row', 'stack', 'tabs', 'tab', 'accordion', 'accordion_item', 'accordion_title', 'filter_bar', 'details', 'modal', 'note',
  'callout', 'if', 'else_if', 'else', 'repeat', 'print_group', 'hidden_in_print', 'only_in_print']

export const pretty = (name: string) => { const t = (name.split('__').pop() || name).replace(/_/g, ' ').trim(); return t ? t[0].toUpperCase() + t.slice(1) : name }

const FIELD_NAMES: Record<string, string> = { url: 'Web address', src: 'Web address', y_fmt: 'Number format', fmt: 'Format', x_fmt: 'Format across', y2_fmt: 'Second axis format' }
export const fieldName = (name: string) => FIELD_NAMES[name] ?? pretty(name)

const NAMES: Record<string, string> = {
  line_chart: 'Line', bar_chart: 'Bar', area_chart: 'Area', horizontal_bar_chart: 'Horizontal bar', combo_chart: 'Combined', pie_chart: 'Pie', funnel_chart: 'Funnel',
  waterfall_chart: 'Waterfall', scatter_chart: 'Scatter', bubble_chart: 'Bubble', histogram: 'Histogram', heatmap: 'Heatmap', calendar_heatmap: 'Calendar', treemap: 'Treemap',
  sankey_chart: 'Sankey (flows)', chord_chart: 'Chord', radar_chart: 'Radar', polar_chart: 'Polar', candlestick: 'Candlestick', sparkline: 'Sparkline', big_value: 'Big number',
  table: 'Table', delta: 'Change', value: 'Value', progress_bars: 'Progress bars', heat_grid: 'Status grid', map: 'Map', area_layer: 'Areas', point_layer: 'Points', heatmap_layer: 'Heat',
  dropdown: 'Dropdown', button_group: 'Buttons', input_tabs: 'Tabs that filter', text_input: 'Text search', range_calendar: 'Date range', period_selector: 'Period', slider: 'Slider',
  toggle: 'On/off switch', table_filter: 'Filter by any column', dimension_grid: 'Clickable lists', date_grain_selector: 'Day, week or month', comparison_selector: 'Compare with',
  row: 'Side by side', stack: 'Stack', tabs: 'Tabs', tab: 'Tab', accordion: 'Sections that open', accordion_item: 'Section', details: 'Details', modal: 'Pop-up', filter_bar: 'Filter bar',
  callout: 'Callout', note: 'Note', if: 'Show only if there is data', repeat: 'Repeat for each value', html: 'HTML and JavaScript', custom_echart: 'Custom chart (ECharts)', custom_map: 'Custom map',
  iframe: 'Another page', image: 'Image', link_button: 'Link button', file: 'File', download: 'Download button', audio: 'Audio', info: 'Info tip', line_break: 'Space', page_break: 'Page break when printing',
  reference_line: 'Reference line', reference_area: 'Shaded area', reference_point: 'Marked point', option: 'Choice', dimension: 'Rows', pivot: 'Columns', measure: 'Values',
  target_comparison: 'A target', benchmark_comparison: 'A benchmark',
}
export const tagName = (tag: string) => NAMES[tag] ?? pretty(tag)

export interface Entry { label: string; block: Block; hint?: string }
const tag = (t: string, attrs: Attrs = {}, label?: string): Entry => ({ label: label ?? tagName(t), block: { kind: 'tag', tag: t, attrs, parts: [] } })
export const GALLERY: [string, Entry[]][] = [
  ['Charts', ['line_chart', 'bar_chart', 'area_chart', 'horizontal_bar_chart', 'combo_chart', 'pie_chart', 'funnel_chart', 'waterfall_chart', 'scatter_chart', 'bubble_chart', 'histogram',
    'heatmap', 'calendar_heatmap', 'treemap', 'sankey_chart', 'chord_chart', 'radar_chart', 'polar_chart', 'candlestick', 'sparkline'].map((t) => tag(t))],
  ['Numbers and tables', ['big_value', 'table', 'delta', 'value', 'progress_bars', 'heat_grid'].map((t) => tag(t))],
  ['Filters for viewers', [tag('dropdown'), tag('dropdown', { multiple: true }, 'Dropdown, pick several'), tag('button_group', { orientation: 'vertical' }, 'Radio buttons, pick one'),
    tag('button_group'), tag('button_group', { multiple: true }, 'Buttons, pick several'), tag('text_input', { id: 'search' }), tag('range_calendar'), tag('period_selector'), tag('slider', { range: true }, 'Number range'), tag('slider'), tag('toggle', { id: 'only' }),
    tag('table_filter'), tag('dimension_grid'), tag('input_tabs'), tag('date_grain_selector', { id: 'grain', default_value: 'month', title: 'Per' }), tag('comparison_selector', { id: 'compare', default_value: 'prior year', title: 'Compare with' })]],
  ['Layout', [tag('row'), tag('tabs'), tag('accordion'), tag('stack'), tag('details'), tag('modal'), tag('callout'), tag('note'), tag('if'), tag('repeat', { id: 'each' }), tag('line_break'), tag('page_break')]],
  ['Text and media', [{ label: 'Text and headings', block: { kind: 'text', text: '' } }, tag('image'), tag('link_button'), tag('download'), tag('file'), tag('audio'), tag('info'), tag('icon'), tag('logo'), tag('clock')]],
  ['Maps', [tag('map')]],
  ['Your own', [{ label: 'SQL query', block: { kind: 'sql', name: '', text: '' } }, tag('html'), tag('custom_echart'), tag('custom_map'), tag('iframe')]],
]

/** The settings that hold the data of a block. dims: what to group by; vals: what to calculate. */
interface Slot { attr: string; label: string; grain?: string; multi?: boolean; optional?: boolean; number?: boolean }
export interface Slots { dims: Slot[]; vals: Slot[] }
const xy: Slots = {
  dims: [{ attr: 'x', label: 'Group by', grain: 'date_grain' }, { attr: 'series', label: 'Split by', optional: true }],
  vals: [{ attr: 'y', label: 'Show', multi: true }, { attr: 'y2', label: 'On a second axis', multi: true, optional: true }],
}
const one = (attr: string, label = 'For each'): Slots => ({ dims: [{ attr, label }], vals: [{ attr: 'value', label: 'Show' }] })
const only: Slots = { dims: [], vals: [{ attr: 'value', label: 'Show' }] }
const flow: Slots = { dims: [{ attr: 'source', label: 'From' }, { attr: 'target', label: 'To' }], vals: [{ attr: 'value', label: 'Show' }] }
const pick: Slots = { dims: [{ attr: 'value_column', label: 'Column to pick from' }], vals: [] }
const layerVals = (a: string, l: string): Slot => ({ attr: a, label: l, optional: true })
export const SLOTS: Record<string, Slots> = {
  line_chart: xy, bar_chart: xy, area_chart: xy,
  combo_chart: { dims: [xy.dims[0]], vals: [] },
  horizontal_bar_chart: { dims: [{ attr: 'y', label: 'Group by', grain: 'date_grain' }, xy.dims[1]], vals: [{ attr: 'x', label: 'Show' }] },
  pie_chart: one('category'), funnel_chart: one('category'),
  treemap: { dims: [{ attr: 'category', label: 'For each' }, { attr: 'group', label: 'Grouped under', optional: true }], vals: only.vals },
  radar_chart: { dims: [{ attr: 'category', label: 'For each' }, xy.dims[1]], vals: only.vals }, polar_chart: { dims: [{ attr: 'category', label: 'For each' }, xy.dims[1]], vals: only.vals },
  heatmap: { dims: [{ attr: 'x', label: 'Across', grain: 'x_date_grain' }, { attr: 'y', label: 'Down', grain: 'y_date_grain' }], vals: only.vals },
  calendar_heatmap: one('date', 'Date'), sankey_chart: flow, chord_chart: flow,
  scatter_chart: { dims: [{ attr: 'series', label: 'One point for each', optional: true }], vals: [{ attr: 'x', label: 'Across' }, { attr: 'y', label: 'Up' }, layerVals('size', 'Size of the point')] },
  bubble_chart: { dims: [{ attr: 'series', label: 'One bubble for each', optional: true }], vals: [{ attr: 'x', label: 'Across' }, { attr: 'y', label: 'Up' }, { attr: 'size', label: 'Size' }] },
  histogram: { dims: [{ attr: 'value', label: 'Number to count in groups', number: true }, xy.dims[1]], vals: [] },
  waterfall_chart: { dims: [xy.dims[0], { attr: 'breakdown', label: 'Break down by', optional: true }], vals: [{ attr: 'y', label: 'Show' }] },
  candlestick: { dims: [xy.dims[0]], vals: [{ attr: 'open', label: 'Open' }, { attr: 'high', label: 'High' }, { attr: 'low', label: 'Low' }, { attr: 'close', label: 'Close' }, layerVals('volume', 'Volume')] },
  sparkline: { dims: [xy.dims[0]], vals: [{ attr: 'y', label: 'Show' }] },
  big_value: only, delta: only, value: only,
  progress_bars: { dims: [{ attr: 'dimension', label: 'For each' }], vals: [{ attr: 'numerator', label: 'Reached' }, { attr: 'denominator', label: 'Out of' }] },
  heat_grid: one('dimension'),
  dimension: { dims: [{ attr: 'value', label: 'Rows', grain: 'date_grain' }], vals: [] }, pivot: { dims: [{ attr: 'value', label: 'Columns', grain: 'date_grain' }], vals: [] },
  measure: only,
  line: { dims: [xy.dims[1]], vals: [{ attr: 'y', label: 'Show' }] }, bar: { dims: [xy.dims[1]], vals: [{ attr: 'y', label: 'Show' }] }, area: { dims: [xy.dims[1]], vals: [{ attr: 'y', label: 'Show' }] },
  scatter: { dims: [xy.dims[1]], vals: [{ attr: 'y', label: 'Show' }] }, bubble: { dims: [xy.dims[1]], vals: [{ attr: 'y', label: 'Show' }, { attr: 'size', label: 'Size' }] },
  area_layer: { dims: [{ attr: 'area_id', label: 'Area' }], vals: [{ attr: 'value', label: 'Show' }] },
  point_layer: { dims: [{ attr: 'lat', label: 'Latitude' }, { attr: 'lng', label: 'Longitude' }], vals: [layerVals('color_value', 'Color by'), layerVals('size_value', 'Size by')] },
  heatmap_layer: { dims: [{ attr: 'lat', label: 'Latitude' }, { attr: 'lng', label: 'Longitude' }], vals: [layerVals('weight', 'Weigh by')] },
  dropdown: pick, button_group: pick, input_tabs: pick, period_selector: { dims: [{ attr: 'value_column', label: 'Date column' }], vals: [] },
  range_calendar: { dims: [{ attr: 'value_column', label: 'Date column' }], vals: [] },
  slider: { dims: [{ attr: 'value_column', label: 'Number column', number: true }], vals: [] },
  repeat: { dims: [{ attr: 'column', label: 'Repeat for each' }], vals: [] },
}
export const CHART_TYPES = [...GALLERY[0][1], ...GALLERY[1][1]].map((e) => e.block.tag!)

export const attribute = (t: Tag | undefined, name: string) => t?.attributes.find((a) => a.name === name)
export const optionsOf = (c: Catalog, s: Shape): unknown[] | undefined => (typeof s.options === 'number' ? c.lists[s.options] : s.options)
/** Some charts take a dbt metric by name, which brings its label and format; the others get max(metric) from the metrics table. */
export const takesMetric = (c: Catalog, t: string) => !!attribute(c.tags[t], 'metric') && !['scatter_chart', 'bubble_chart', 'progress_bars', 'dimension_grid'].includes(t)
export const strings = (v: unknown): string[] => (Array.isArray(v) ? v : v === undefined || v === null || v === '' ? [] : [v]).filter((x): x is string => typeof x === 'string')

export type Source = { from: 'metric' } | { from: 'model'; name: string } | { from: 'query'; name: string } | null
export function sourceOf(attrs: Attrs | null | undefined, parts?: Part[]): Source {
  const data = attrs?.data
  if (typeof data === 'string' && data) {
    if (data.toLowerCase() === METRICS) return { from: 'metric' }
    if (data.toLowerCase().startsWith('dbt.')) return { from: 'model', name: data.slice(4) }
    return { from: 'query', name: data }
  }
  if (strings(attrs?.metric).length || parts?.some((p) => strings(p.attrs.metric).length)) return { from: 'metric' }
  for (const p of parts ?? []) if (p.attrs.data) return sourceOf(p.attrs)
  return null
}
export const dataOf = (s: Source) => (!s ? undefined : s.from === 'metric' ? METRICS : s.from === 'model' ? `dbt.${s.name}` : s.name)
export const sameSource = (a: Source, b: Source) => !!a && !!b && a.from === b.from && (a as { name?: string }).name?.toLowerCase() === (b as { name?: string }).name?.toLowerCase()

export const metricIn = (expr: string) => /^max\(\s*(\w+)\s*\)$/i.exec(expr)?.[1]
/** The metrics a block shows, however they are written. */
export function metricsOf(c: Catalog, b: Block): string[] {
  const own = (t: string, a: Attrs) => [...(t === 'dimension_grid' ? [] : strings(a.metric)), ...(SLOTS[t]?.vals ?? []).flatMap((s) => strings(a[s.attr]).map(metricIn))]
  void c
  return [...own(b.tag!, b.attrs ?? {}), ...(b.parts ?? []).flatMap((p) => own(p.tag, p.attrs))].filter((x): x is string => !!x)
}

export interface Dim { expr: string; grain?: unknown }
/** What a chart shows, apart from how: kept when the type changes. */
interface Meaning { dims: Dim[]; vals: string[] }
const isMetric = (s: Source) => s?.from === 'metric'

export function meaning(c: Catalog, b: Block): Meaning {
  const a = b.attrs ?? {}, slots = SLOTS[b.tag!] ?? { dims: [], vals: [] }
  const dims: Dim[] = [], vals: string[] = []
  const add = (t: string, at: Attrs) => {
    for (const s of SLOTS[t]?.dims ?? []) if (typeof at[s.attr] === 'string') dims.push({ expr: at[s.attr] as string, grain: s.grain ? at[s.grain] : undefined })
    if (takesMetric(c, t)) vals.push(...strings(at.metric).map((m) => `max(${m})`))
    for (const s of SLOTS[t]?.vals ?? []) vals.push(...strings(at[s.attr]))
  }
  add(b.tag!, a)
  for (const p of b.parts ?? []) add(p.tag, p.attrs)
  // a metric chart without x runs over time
  if (strings(a.metric).length && slots.dims[0]?.grain && !a[slots.dims[0].attr]) dims.unshift({ expr: 'metric_time', grain: a[slots.dims[0].grain] })
  return { dims: dims.filter((d, i) => dims.findIndex((x) => x.expr === d.expr) === i), vals: [...new Set(vals)] }
}

/** One value (or several) in its place: by name where the chart takes metrics, else as a calculation. */
export function setValue(c: Catalog, t: string, attrs: Attrs, slot: Slot, exprs: string[], source: Source): Attrs {
  const out = { ...attrs }
  const first = SLOTS[t]?.vals[0]?.attr === slot.attr
  if (first && takesMetric(c, t)) {
    delete out.metric
    if (isMetric(source)) {
      delete out[slot.attr]; delete out.data
      const names = exprs.map(metricIn).filter((x): x is string => !!x)
      if (names.length) return { metric: names.length > 1 && slot.multi ? names : names[0], ...out }
      return { data: METRICS, ...out }
    }
  }
  if (!exprs.length) delete out[slot.attr]
  else out[slot.attr] = slot.multi && exprs.length > 1 ? exprs : exprs[0]
  return out
}

const SHARED = ['title', 'subtitle', 'info', 'info_link', 'info_link_title', 'filters', 'where', 'having', 'limit', 'date_range', 'cross_filter', 'width', 'height', 'legend', 'legend_location']
export function convert(c: Catalog, b: Block, to: string): Block {
  if (b.tag === to) return b
  const { dims, vals } = meaning(c, b), source = sourceOf(b.attrs, b.parts), a = b.attrs ?? {}, slots = SLOTS[to]
  const kept = Object.fromEntries(Object.entries(a).filter(([k]) => SHARED.includes(k) && attribute(c.tags[to], k)))
  const data = dataOf(source)
  let attrs: Attrs = data ? { data } : {}
  const parts: Part[] = []
  const grained = (d: Dim, attr?: string): Attrs => (attr && d.grain ? { [attr]: d.grain } : {})
  if (to === 'histogram') { // counts rows by a number, so it takes the column itself and no metrics
    const column = isMetric(source) ? undefined : vals.map((v) => /^(?:sum|avg|min|max)\((\w+)\)$/i.exec(v)?.[1]).find(Boolean)
    if (isMetric(source)) attrs = {}
    else if (column) attrs.value = column
  } else if (to === 'table') {
    dims.forEach((d) => parts.push({ tag: 'dimension', attrs: { value: d.expr, ...grained(d, 'date_grain') } }))
    vals.forEach((v) => parts.push({ tag: 'measure', attrs: setValue(c, 'measure', {}, SLOTS.measure.vals[0], [v], source) }))
    parts.forEach((p) => { delete p.attrs.data })
  } else {
    // a pie or a funnel has no time step: there the category goes first, and dates last
    const first = slots.dims[0]
    const sorted = first && !first.grain && first.attr !== 'date' ? [...dims.filter((d) => !d.grain), ...dims.filter((d) => d.grain)] : dims
    slots.dims.forEach((s, i) => { const d = sorted[i]; if (d) attrs = { ...attrs, [s.attr]: d.expr, ...grained(d, s.grain) } })
    if (to === 'combo_chart') {
      vals.forEach((v, i) => { const p = setValue(c, 'bar', {}, SLOTS.bar.vals[0], [v], source); delete p.data; parts.push({ tag: i ? 'line' : 'bar', attrs: p }) })
      if (isMetric(source) && parts.length) delete attrs.data
    }
    let rest = [...vals]
    slots.vals.forEach((s) => {
      const mine = s.multi && !s.optional ? rest : rest.slice(0, 1)
      if (s.optional && s.attr === 'y2') return
      if (mine.length) attrs = setValue(c, to, attrs, s, mine, source)
      rest = rest.slice(mine.length)
    })
  }
  return { kind: 'tag', tag: to, attrs: { ...attrs, ...kept }, parts }
}

const ADDS_UP = /^(sum|count)\((?!\s*distinct)/i
/** What the person would want without knowing to ask: numbers that do not add up are not stacked, a flat axis title. */
export function finish(c: Catalog, b: Block, fields: Fields | null): Block {
  if (b.kind !== 'tag' || !b.attrs) return b
  const a: Attrs = { ...b.attrs }
  for (const [k, v] of Object.entries(a)) if (v === undefined || v === '' || (Array.isArray(v) && !v.length)) delete a[k]
  const { vals } = meaning(c, b)
  const many = !!a.series || strings(a.metric).length > 1 || (Array.isArray(a.y) && a.y.length > 1)
  if (['bar_chart', 'area_chart', 'horizontal_bar_chart'].includes(b.tag!) && many && a.stacked === undefined) {
    const adds = (v: string) => { const m = metricIn(v); return m && sourceOf(a)?.from === 'metric' ? fields?.metrics.find((x) => x.name === m)?.additive ?? true : ADDS_UP.test(v) }
    if (!vals.every(adds)) a.stacked = false
  }
  if (b.tag === 'horizontal_bar_chart' && !a.x_axis_options && typeof a.x === 'string' && sourceOf(a)?.from === 'metric' && metricIn(a.x)) a.x_axis_options = { title: pretty(metricIn(a.x)!) }
  return { ...b, attrs: a }
}

export const partHolders = (c: Catalog, t: string) => { const k = c.tags[t]?.children; return !LAYOUT.includes(t) && k?.length ? k.filter((x) => !c.tags[x]?.hidden) : [] }

const CALCS: Record<string, string> = { sum: 'Sum of', avg: 'Average', min: 'Lowest', max: 'Highest', count: 'Number of' }
const inWords = (x: string) => {
  const metric = metricIn(x), m = /^(sum|avg|min|max|count)\(\s*(distinct\s+)?(\w+|\*)\s*\)$/i.exec(x)
  if (m) return m[3] === '*' ? 'Number of rows' : `${metric && m[1] === 'max' ? 'Highest' : CALCS[m[1].toLowerCase()]} ${pretty(m[3]).toLowerCase()}`
  return x
}

/** The name of a block in the list. */
export function blockLabel(b: Block): { type: string; name: string } {
  if (b.kind === 'text') return { type: /^#/.test(b.text ?? '') ? 'Heading' : 'Text', name: (b.text ?? '').replace(/<!--.*?-->/gs, '').replace(/[#*_`>]/g, '').trim().split('\n')[0].slice(0, 80) || 'Comment' }
  if (b.kind === 'sql') return { type: 'Query', name: b.name ?? '' }
  const a = b.attrs ?? {}
  const from = sourceOf(a, b.parts)
  const slots = SLOTS[b.tag ?? '']
  const calc = [...(slots?.vals ?? []).flatMap((s) => strings(a[s.attr])), ...(b.parts ?? []).filter((p) => p.tag !== 'dimension' && p.tag !== 'pivot').flatMap((p) => (SLOTS[p.tag]?.vals ?? []).flatMap((s) => strings(p.attrs[s.attr])))].map(inWords)
  const by = slots?.vals.length && b.tag !== 'histogram' ? slots.dims.map((d) => a[d.attr]).find((x) => typeof x === 'string' && /^\w+$/.test(x)) : undefined
  const shown = calc.length ? calc.join(', ') + (by ? ` by ${pretty(by as string).toLowerCase()}` : '') : ''
  const named = strings(a.title)[0] || strings(a.label)[0] || strings(a.metric).map(pretty).join(', ')
    || (b.parts ?? []).flatMap((p) => strings(p.attrs.metric)).map(pretty).join(', ') || shown || (from && from.from !== 'metric' ? pretty(from.name) : '') || strings(a.id)[0]
  return { type: tagName(b.tag ?? ''), name: named ? pretty2(named) : '' }
}
const pretty2 = (s: string) => (/^[a-z_]+$/.test(s) ? pretty(s) : s)

export function* walk(blocks: Block[], above: Path = []): Generator<[Path, Block]> {
  for (const [i, b] of blocks.entries()) { yield [[...above, i], b]; if (b.children) yield* walk(b.children, [...above, i]) }
}
export const at = (blocks: Block[], path: Path): Block | undefined => path.reduce<Block | undefined>((b, i, n) => (n ? b?.children?.[i] : blocks[i]), undefined)

// ---- conditions (WHERE) ------------------------------------------------------------------------------------------

/** Split at each "and" that is outside brackets and quotes; the same rule as the server's. */
export function fragments(where: string): string[] {
  const out: string[] = []
  let depth = 0, quote = false, last = 0
  for (let i = 0; i < where.length; i++) {
    const ch = where[i]
    if (ch === "'") quote = !quote
    else if (!quote) {
      if (ch === '(') depth++
      if (ch === ')') depth--
      if (!depth && /^\sand\s/i.test(where.slice(i, i + 5)) && !/\bbetween\s+\S+$/i.test(where.slice(last, i))) { out.push(where.slice(last, i)); i += 4; last = i + 1 }
    }
  }
  return [...out, where.slice(last)].map((x) => x.trim()).filter(Boolean)
}
export interface Condition { field: string; op: string; value: string }
export const OPS: [string, string][] = [['=', 'is'], ['!=', 'is not'], ['in', 'is one of'], ['ilike', 'contains'], ['>', 'more than'], ['>=', 'at least'], ['<', 'less than'], ['<=', 'at most'], ['is null', 'is empty'], ['is not null', 'is not empty']]
export function readCondition(text: string): Condition | null {
  const empty = /^(\w+)\s+(is (?:not )?null)$/i.exec(text)
  if (empty) return { field: empty[1], op: empty[2].toLowerCase(), value: '' }
  const m = /^(\w+)\s*(=|!=|>=|<=|>|<|\bin\b|\bi?like\b)\s*('(?:[^']|'')*'|-?\d+(?:\.\d+)?|\((?:'(?:[^']|'')*'|[-\d., ])*\))$/i.exec(text)
  if (!m || text.includes('{{')) return null
  const items = [...m[3].matchAll(/'((?:[^']|'')*)'|(-?\d+(?:\.\d+)?)/g)].map((x) => (x[1] ?? x[2]).replace(/''/g, "'"))
  const like = /like/i.test(m[2])
  if (like && !/^%.*%$/.test(items[0] ?? '')) return null
  return { field: m[1], op: like ? 'ilike' : m[2].toLowerCase(), value: like ? items[0].slice(1, -1) : items.join(', ') }
}
export function writeCondition(c: Condition, number: boolean): string {
  if (c.op.startsWith('is ')) return `${c.field} ${c.op}`
  const one = (v: string) => (number && /^-?\d+(\.\d+)?$/.test(v.trim()) ? v.trim() : `'${v.trim().replace(/'/g, "''")}'`)
  if (c.op === 'in') return `${c.field} in (${c.value.split(',').map((v) => v.trim()).filter(Boolean).map(one).join(', ')})`
  if (c.op === 'ilike') return `${c.field} ilike '%${c.value.trim().replace(/'/g, "''")}%'`
  return `${c.field} ${c.op} ${one(c.value)}`
}

// ---- filters for viewers -------------------------------------------------------------------------------------------

/** How charts follow a filter: named in their filters, or written into one of their settings. */
export const followsAs = (tag: string): 'filters' | 'where' | 'date_grain' | 'comparison' =>
  tag === 'text_input' || tag === 'toggle' ? 'where' : tag === 'date_grain_selector' ? 'date_grain' : tag === 'comparison_selector' ? 'comparison' : 'filters'
export const uses = (v: unknown, id: string): boolean => (typeof v === 'string' ? new RegExp(`\\{\\{\\s*${id}\\b`).test(v) : Array.isArray(v) ? v.some((x) => uses(x, id)) : !!v && typeof v === 'object' && Object.values(v).some((x) => uses(x, id)))
export const followsFilter = (b: Block, id: string) => !!b.attrs && !!id && (strings(b.attrs.filters).includes(id) || uses({ w: b.attrs.where, g: b.attrs.date_grain, c: b.attrs.comparison }, id))
export const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').replace(/^(\d)/, 'f_$1') || 'filter'

/** What a block of your own code starts with. */
export const START: Record<string, string> = {
  html: '<div id="hello" style="padding: 12px"></div>\n<script>\n  // A SQL query on this page is read with: const rows = await evidence.query("its_name")\n  function draw() {\n    document.getElementById("hello").textContent = "Hello from your own block"\n  }\n  evidence.subscribe(draw) // again when a filter changes\n  draw()\n  evidence.ready()\n</script>',
}

/** What is still missing before a block can be shown or saved; null when it is complete. */
export function missing(c: Catalog, b: Block): string | null {
  if (b.kind === 'text' || b.kind === 'raw') return b.text?.trim() ? null : 'Write some text.'
  if (b.kind === 'sql') return !b.name ? 'Give the query a name.' : b.text?.trim() ? null : 'Write the query.'
  const t = c.tags[b.tag!], a = b.attrs ?? {}
  const lacks = (name: string) => a[name] === undefined || a[name] === '' || (Array.isArray(a[name]) && !(a[name] as unknown[]).length)
  if (t?.body) return b.body?.trim() ? (attribute(t, 'data')?.required && lacks('data') ? 'Pick where the data comes from.' : null) : 'Write the code.'
  const slots = SLOTS[b.tag!]
  const wantsData = attribute(t, 'data')
  if (wantsData && (wantsData.required || wantsData.suggested) && !sourceOf(a, b.parts)) return 'Pick where the data comes from.'
  if (wantsData && a.data === 'dbt.') return 'Pick a model.'
  for (const s of slots?.vals ?? []) if (!s.optional && lacks(s.attr) && !(slots.vals[0] === s && !lacks('metric'))) return `Pick what to show${s.label !== 'Show' ? `: ${s.label.toLowerCase()}` : ''}.`
  for (const s of slots?.dims ?? []) if (!s.optional && lacks(s.attr) && !(s.grain && !lacks('metric')) && !(b.tag === 'combo_chart' && sourceOf(a, b.parts)?.from === 'metric')) return `Pick ${s.label.toLowerCase()}.`
  if (b.tag === 'table' && sourceOf(a)?.from === 'metric' && !b.parts?.length) return 'Add rows and values.'
  if (b.tag === 'combo_chart' && !b.parts?.length) return 'Add bars, lines or areas.'
  if (b.tag === 'map' && !b.parts?.length) return 'Add a layer.'
  for (const p of b.parts ?? []) {
    const m = missing(c, { kind: 'tag', tag: p.tag, attrs: { data: 'x', ...p.attrs } })
    if (m && !(p.attrs.metric && /what to show/.test(m))) return `${tagName(p.tag)}: ${m[0].toLowerCase()}${m.slice(1)}`
  }
  if (b.tag === 'image' && lacks('url') && lacks('data')) return 'Give the address of the image.'
  const other = t?.attributes.find((x) => x.required && lacks(x.name))
  return other ? `Fill in: ${fieldName(other.name).toLowerCase()}.` : null
}
