import { useEffect, useMemo, useState } from 'react'
import { api } from '../../api'
import Combobox from '../Combobox'
import { Labelled, Setting } from './Settings'
import {
  CHART_TYPES, METRICS, OPS, SLOTS, attribute, blockLabel, convert, dataOf, followsAs, fragments, metricIn, metricsOf, optionsOf, partHolders, pretty, readCondition, sameSource, setValue, slug,
  sourceOf, strings, tagName, takesMetric, uses, walk, writeCondition,
  type Attribute, type Attrs, type Block, type Catalog, type Choice, type Fields, type Part, type Path, type Source,
} from './model'

export interface Follow { as: string; paths: Path[]; where?: string }
interface Ctx { catalog: Catalog; fields: Fields; root: string; blocks: Block[]; queries: string[]; filters: { id: string; label: string }[] }

const kept = new Map<string, Promise<{ columns: { name: string; kind: string }[] }>>()
function useChoices(ctx: Ctx, source: Source, metrics: string[]): Choice[] {
  const model = source?.from === 'model' && source.name ? source.name : ''
  const [found, setFound] = useState<{ model: string; columns: { name: string; kind: string }[] }>({ model: '', columns: [] })
  useEffect(() => {
    if (!model) return
    let live = true
    const url = `${ctx.root}/fields?model=${encodeURIComponent(model)}`
    if (!kept.has(url)) { kept.set(url, api.get(url)); setTimeout(() => kept.delete(url), 60_000) }
    kept.get(url)!.then((r) => { if (live) setFound({ model, columns: r.columns }) }, () => { kept.delete(url); if (live) setFound({ model, columns: [] }) })
    return () => { live = false }
  }, [model, ctx.root])
  const picked = metrics.join(',')
  return useMemo(() => {
    if (source?.from === 'metric') {
      const mine = ctx.fields.metrics.filter((m) => picked.split(',').includes(m.name))
      const all = Object.keys(ctx.fields.dimensions)
      const shared = mine.length ? mine[0].dimensions.filter((d) => mine.every((m) => m.dimensions.includes(d))) : all
      return [{ name: 'metric_time', label: 'Time', time: true, number: false },
        ...shared.map((d) => ({ name: d, label: `${pretty(d)} (${d.split('__').slice(0, -1).join(' › ') || d})`, time: ctx.fields.dimensions[d.toLowerCase()]?.type === 'time', number: false }))]
    }
    return found.model === model ? found.columns.map((c) => ({ name: c.name, label: c.name, time: c.kind === 'time', number: c.kind === 'number' })) : []
  }, [source?.from, model, found, picked, ctx.fields])
}

const AGGS: [string, string][] = [['count', 'Number of rows'], ['sum', 'Sum of'], ['avg', 'Average of'], ['count_distinct', 'Different values of'], ['min', 'Lowest'], ['max', 'Highest'], ['sql', 'Write SQL']]
const readAgg = (x: string): { agg: string; column: string } => {
  if (/^count\(\s*\*\s*\)$/i.test(x)) return { agg: 'count', column: '' }
  const d = /^count\(\s*distinct\s+(\w*)\s*\)$/i.exec(x) ?? undefined
  if (d) return { agg: 'count_distinct', column: d[1] }
  const m = /^(sum|avg|min|max)\(\s*(\w*)\s*\)$/i.exec(x)
  return m ? { agg: m[1].toLowerCase(), column: m[2] } : { agg: 'sql', column: '' }
}
const writeAgg = (agg: string, column: string) => (agg === 'count' ? 'count(*)' : agg === 'count_distinct' ? `count(distinct ${column})` : `${agg}(${column})`)

/** What to calculate: dbt metrics by name, or a calculation on a column. */
function Values({ ctx, source, choices, value, onChange, label, multi, optional }: {
  ctx: Ctx; source: Source; choices: Choice[]; value: string[]; onChange: (v: string[]) => void; label: string; multi?: boolean; optional?: boolean
}) {
  if (source?.from === 'metric' && value.every((v) => !v || metricIn(v))) {
    const options = ctx.fields.metrics.map((m) => ({ value: m.name, label: m.label, hint: m.description || m.name }))
    const names = value.map(metricIn).filter((x): x is string => !!x)
    return (
      <div className="field"><label>{label}</label>
        {multi ? <Combobox multiple ariaLabel={label} placeholder={optional ? 'Nothing' : 'Pick a metric'} value={names} onChange={(n) => onChange(n.map((x) => `max(${x})`))} options={options} />
          : <div className="row"><Combobox ariaLabel={label} style={{ flex: 1 }} placeholder={optional ? 'Nothing' : 'Pick a metric'} value={names[0] ?? ''} onChange={(n) => onChange([`max(${n})`])} options={options} />{optional && names.length > 0 && <button className="icon" aria-label={`Clear ${label}`} onClick={() => onChange([])}>✕</button>}</div>}
      </div>
    )
  }
  const list = value.length || optional ? value : ['']
  const set = (i: number, x: string) => onChange(value.length ? value.map((v, j) => (j === i ? x : v)) : [x])
  return (
    <div className="field"><label>{label}</label>
      {list.map((x, i) => {
        const now = x ? readAgg(x) : { agg: '', column: '' }
        const columns = choices.filter((c) => c.number || !['sum', 'avg'].includes(now.agg))
        return (
          <div className="row cb-line" key={i}>
            <select aria-label={`${label}: calculation`} value={now.agg} onChange={(e) => set(i, e.target.value === 'sql' ? (x && x !== 'count(*)' && now.column ? x : ' ') : writeAgg(e.target.value, now.column))}>
              {!x && <option value="">Pick one</option>}{AGGS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
            {now.agg === 'sql' ? <input className="mono" aria-label={`${label}: SQL`} value={x.trimStart()} placeholder="sum(amount) / count(*)" onChange={(e) => set(i, e.target.value || ' ')} />
              : now.agg && now.agg !== 'count' && (choices.length ? (
                <select aria-label={`${label}: column`} value={now.column} onChange={(e) => set(i, writeAgg(now.agg, e.target.value))}>
                  <option value="">Pick a column</option>{now.column && !columns.some((c) => c.name === now.column) && <option>{now.column}</option>}{columns.map((c) => <option key={c.name}>{c.name}</option>)}</select>
              ) : <input className="mono" aria-label={`${label}: column`} value={now.column} placeholder="column" onChange={(e) => set(i, writeAgg(now.agg, e.target.value.replace(/\W/g, '')))} />)}
            {(list.length > 1 || (optional && x)) && <button className="icon" aria-label={`Remove from ${label}`} onClick={() => onChange(value.filter((_, j) => j !== i))}>✕</button>}
          </div>
        )
      })}
      {((multi && list.length > 0) || !list.length) && list.length < 8 && <button className="link" onClick={() => onChange([...list, list.length ? 'sum()' : 'count(*)'])}>{list.length ? 'Add another value' : 'Add a value'}</button>}
    </div>
  )
}

/** A column or dimension to group by, with its time step. */
function Dimension({ ctx, choices, value, onChange, label, grain, onGrain, grains, optional, number }: {
  ctx: Ctx; choices: Choice[]; value: string; onChange: (v: string, time: boolean) => void; label: string; grain?: unknown; onGrain?: (g: unknown) => void; grains?: Attribute; optional?: boolean; number?: boolean
}) {
  const known = choices.some((c) => c.name.toLowerCase() === value.toLowerCase())
  const [own, setOwn] = useState(false)
  const writing = own || !choices.length || (!!value && !known)
  const isTime = choices.some((c) => c.name.toLowerCase() === value.toLowerCase() && c.time) || grain !== undefined
  const listed = number ? choices.filter((c) => c.number) : choices
  return (
    <div className="row cb-line">
      <div className="field"><label>{label}</label>
        {writing && !(choices.length && !value && !own) ? (
          <div className="row"><input className="mono" style={{ flex: 1, minWidth: 0 }} aria-label={label} value={value} placeholder="column or SQL" onChange={(e) => onChange(e.target.value, false)} />
            {choices.length > 0 && <button className="icon" title="Pick from the list" aria-label={`${label}: pick from the list`} onClick={() => { setOwn(false); onChange('', false) }}>✕</button>}</div>
        ) : (
          <select aria-label={label} value={listed.find((c) => c.name.toLowerCase() === value.toLowerCase())?.name ?? ''} onChange={(e) => { if (e.target.value === '\n') { setOwn(true); return } onChange(e.target.value, choices.some((c) => c.name === e.target.value && c.time)) }}>
            <option value="">{optional ? 'Nothing' : 'Pick one'}</option>{listed.map((c) => <option key={c.name} value={c.name}>{c.label}</option>)}<option value={'\n'}>Write SQL…</option></select>
        )}
      </div>
      {grains && onGrain && value && isTime && (
        <div className="field cb-grain"><label>Per</label>{typeof grain === 'object' && grain !== null
          ? <Setting catalog={ctx.catalog} field={grains} value={grain} onChange={onGrain} label={`${label}: per`} />
          : <select aria-label={`${label}: per`} value={String(grain ?? '')} onChange={(e) => onGrain(e.target.value || undefined)}><option value="">{choices.some((c) => c.name === 'metric_time') ? 'default' : 'exact date'}</option>{optionsOf(ctx.catalog, grains)?.map((g) => <option key={String(g)}>{String(g)}</option>)}</select>}</div>
      )}
    </div>
  )
}

function SourcePicker({ ctx, source, onChange, metricsOk = true }: { ctx: Ctx; source: Source; onChange: (s: Source) => void; metricsOk?: boolean }) {
  const from = source?.from
  return (
    <>
      <div className="field"><label>Data</label>
        <div className="seg" role="group" aria-label="Where the data comes from">
          {metricsOk && <button className={from === 'metric' ? 'on' : ''} aria-pressed={from === 'metric'} onClick={() => from !== 'metric' && onChange({ from: 'metric' })}>dbt metrics</button>}
          <button className={from === 'model' ? 'on' : ''} aria-pressed={from === 'model'} onClick={() => from !== 'model' && onChange({ from: 'model', name: '' })}>A model</button>
          {(ctx.queries.length > 0 || from === 'query') && <button className={from === 'query' ? 'on' : ''} aria-pressed={from === 'query'} onClick={() => from !== 'query' && onChange({ from: 'query', name: ctx.queries[0] ?? '' })}>A query</button>}
        </div>
      </div>
      {from === 'metric' && !ctx.fields.metrics.length && <p className="sub">This project has no dbt metrics yet. Define one in a semantic model and build the project, or use a model.</p>}
      {source?.from === 'model' && <div className="field"><label>Model</label><Combobox ariaLabel="Model" placeholder="Pick a model" value={source.name} onChange={(name) => onChange({ from: 'model', name })} options={ctx.fields.models.map((m) => ({ value: m, label: m }))} /></div>}
      {source?.from === 'query' && <div className="field"><label>Query</label><Combobox freeText whole ariaLabel="Query" value={source.name} onChange={(name) => onChange({ from: 'query', name })} options={ctx.queries.map((m) => ({ value: m, label: m }))} /></div>}
    </>
  )
}

function Conditions({ choices, value, onChange, filters }: { choices: Choice[]; value: string; onChange: (v: string | undefined) => void; filters: Ctx['filters'] }) {
  const [open, setOpen] = useState<{ field: string; op: string; value: string } | null>(null) // a line that is not complete yet
  const parts = fragments(value)
  const put = (list: string[]) => onChange(list.length ? list.join(' and ') : undefined)
  const number = (f: string) => choices.find((c) => c.name === f)?.number ?? false
  const row = (c: { field: string; op: string; value: string }, change: (c: { field: string; op: string; value: string }) => void, remove: () => void, key: number) => (
    <div className="row cb-line" key={key}>
      {choices.length ? <select aria-label="Filter field" value={c.field} onChange={(e) => change({ ...c, field: e.target.value })}><option value="">Field</option>{c.field && !choices.some((x) => x.name === c.field) && <option>{c.field}</option>}{choices.map((x) => <option key={x.name} value={x.name}>{x.label}</option>)}</select>
        : <input className="mono" aria-label="Filter field" placeholder="column" value={c.field} onChange={(e) => change({ ...c, field: e.target.value.replace(/\W/g, '') })} />}
      <select aria-label="Filter condition" value={c.op} onChange={(e) => change({ ...c, op: e.target.value })}>{OPS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
      {!c.op.startsWith('is ') && <input aria-label="Filter value" value={c.value} placeholder={c.op === 'in' ? 'a, b' : choices.find((x) => x.name === c.field)?.time ? '2026-01-31' : 'Value'} onChange={(e) => change({ ...c, value: e.target.value })} />}
      <button className="icon" aria-label="Remove this filter" onClick={remove}>✕</button>
    </div>
  )
  const done = (c: { field: string; op: string; value: string }) => !!c.field && (c.op.startsWith('is ') || !!c.value.trim())
  return (
    <div className="field"><label>Only show</label>
      {parts.map((p, i) => {
        const c = readCondition(p)
        const set = (x: string) => put(parts.map((y, j) => (j === i ? x : y)))
        const remove = () => put(parts.filter((_, j) => j !== i))
        const filter = filters.find((f) => uses(p, f.id))
        if (filter) return <div className="row cb-line" key={i}><span className="sub" style={{ flex: 1 }}>Follows {filter.label}</span><button className="icon" aria-label={`Stop following ${filter.label}`} onClick={remove}>✕</button></div>
        if (c) return row(c, (n) => (done(n) ? set(writeCondition(n, number(n.field))) : (setOpen(n), remove())), remove, i)
        return <div className="row cb-line" key={i}><input className="mono" aria-label="Condition in SQL" value={p} onChange={(e) => set(e.target.value)} /><button className="icon" aria-label="Remove this filter" onClick={remove}>✕</button></div>
      })}
      {open && row(open, (n) => { if (done(n)) { put([...parts, writeCondition(n, number(n.field))]); setOpen(null) } else setOpen(n) }, () => setOpen(null), -1)}
      {!open && <button className="link" onClick={() => setOpen({ field: '', op: '=', value: '' })}>Add a condition</button>}
    </div>
  )
}

const GROUPS: [string, string][] = [['main', ''], ['values', 'More about the data'], ['text', 'Title and notes'], ['data', 'Filters and period'], ['look', 'Appearance']]

/** The settings of one tag: its data first, then everything else Evidence offers for it. */
function Tagged({ ctx, tag, attrs, parts, onChange, source, inside }: {
  ctx: Ctx; tag: string; attrs: Attrs; parts?: Part[]; onChange: (a: Attrs) => void; source: Source; inside?: boolean
}) {
  const t = ctx.catalog.tags[tag], slots = SLOTS[tag] ?? { dims: [], vals: [] }
  const metrics = metricsOf(ctx.catalog, { kind: 'tag', tag, attrs, parts })
  const choices = useChoices(ctx, source, metrics)
  const set = (name: string, v: unknown) => { const n = { ...attrs, [name]: v }; if (v === undefined || v === '') delete n[name]; onChange(n) }
  const named = takesMetric(ctx.catalog, tag)
  const taken = new Set(['data', 'metric', 'where', 'filters', 'date_range', 'id', ...slots.dims.flatMap((d) => [d.attr, ...(d.grain ? [d.grain] : [])]), ...slots.vals.map((v) => v.attr)])
  if (tag === 'dimension_grid') taken.delete('metric')
  const times = choices.filter((c) => c.time)
  const range = attrs.date_range as { range?: string; date?: string } | string | undefined
  const rangeField = attribute(t, 'date_range')
  const periodOk = rangeField && (range === undefined || (typeof range === 'object' && !('$raw' in range)))
  const wide = (slot: { attr: string; optional?: boolean }) => !(slot.attr === 'y2' && source?.from === 'metric')
  return (
    <>
      {slots.vals.filter(wide).map((v, i) => (
        <Values key={v.attr} ctx={ctx} source={source} choices={choices} label={v.label} multi={v.multi} optional={v.optional}
          value={i === 0 && named && strings(attrs.metric).length ? strings(attrs.metric).map((m) => `max(${m})`) : strings(attrs[v.attr])}
          onChange={(x) => { const n = setValue(ctx.catalog, tag, attrs, v, x, source); if (inside) delete n.data; onChange(n) }} />
      ))}
      {slots.dims.map((d) => {
        const implied = d.grain && source?.from === 'metric' && !attrs[d.attr] && (strings(attrs.metric).length > 0 || tag === 'combo_chart') ? 'metric_time' : ''
        return <Dimension key={d.attr} ctx={ctx} choices={choices} label={d.label} optional={d.optional} number={d.number} value={typeof attrs[d.attr] === 'string' ? (attrs[d.attr] as string) : implied}
          grain={d.grain ? attrs[d.grain] : undefined} grains={d.grain ? attribute(t, d.grain) : undefined} onGrain={(g) => set(d.grain!, g)}
          onChange={(x, time) => { const n = { ...attrs, [d.attr]: x }; if (!x) delete n[d.attr]; if (d.grain) { if (time) n[d.grain] ??= 'month'; else delete n[d.grain] } onChange(n) }} />
      })}
      {periodOk && (source?.from !== 'model' || times.length > 0 || range) && !inside && (
        <div className="row cb-line">
          <div className="field"><label>Period</label><Setting catalog={ctx.catalog} field={{ ...rangeField.fields!.find((f) => f.name === 'range')! }} value={(range as { range?: string })?.range} label="Period"
            onChange={(r) => set('date_range', r ? { range: r, ...(source?.from === 'metric' ? { date: 'metric_time' } : (range as { date?: string })?.date ? { date: (range as { date: string }).date } : times[0] ? { date: times[0].name } : {}) } : undefined)} /></div>
          {source?.from === 'model' && range && times.length > 1 && <div className="field"><label>Of</label><select aria-label="Date of the period" value={(range as { date?: string }).date ?? ''} onChange={(e) => set('date_range', { ...(range as object), date: e.target.value })}>{times.map((c) => <option key={c.name}>{c.name}</option>)}</select></div>}
        </div>
      )}
      {attribute(t, 'filters') && !inside && ctx.filters.length > 0 && !t.input && (
        <div className="field"><label>Follows these filters</label><Combobox multiple ariaLabel="Filters it follows" placeholder="None" value={strings(attrs.filters)} onChange={(v) => set('filters', v.length ? v : undefined)}
          options={[...ctx.filters, ...strings(attrs.filters).filter((f) => !ctx.filters.some((x) => x.id === f)).map((id) => ({ id, label: id }))].map((f) => ({ value: f.id, label: f.label, hint: f.id }))} /></div>
      )}
      {attribute(t, 'where') && (typeof attrs.where === 'string' || attrs.where === undefined) && (source || attrs.where) && <Conditions choices={choices} value={(attrs.where as string) ?? ''} onChange={(v) => set('where', v)} filters={ctx.filters} />}
      {GROUPS.map(([group, title]) => {
        const list = t?.attributes.filter((a) => a.group === group && !taken.has(a.name)) ?? []
        const many = list.filter((a) => attrs[a.name] !== undefined).length
        if (!list.length) return null
        const body = list.map((a) => <Labelled key={a.name} field={a}><Setting catalog={ctx.catalog} field={a} value={attrs[a.name]} onChange={(v) => set(a.name, v)} /></Labelled>)
        if (!title) return <div key={group}>{body}</div>
        return <details key={group} className="cb-more"><summary>{title}{many > 0 && <span className="badge">{many}</span>}</summary>{body}</details>
      })}
      {Object.keys(attrs).filter((k) => !attribute(t, k)).map((k) => <Labelled key={k} field={{ name: k, kind: 'any' }}><Setting catalog={ctx.catalog} field={{ name: k, kind: 'any' }} value={attrs[k]} onChange={(v) => set(k, v)} /></Labelled>)}
    </>
  )
}

/** The rows, columns and values of a table, the bars and lines of a combined chart, the layers of a map. */
function Parts({ ctx, block, onChange, source }: { ctx: Ctx; block: Block; onChange: (p: Part[]) => void; source: Source }) {
  const parts = block.parts ?? [], kinds = partHolders(ctx.catalog, block.tag!)
  const [open, setOpen] = useState(-1)
  const move = (i: number, by: number) => { const n = [...parts]; const [x] = n.splice(i, 1); n.splice(i + by, 0, x); onChange(n); setOpen(-1) }
  const first = (tag: string): Attrs => (tag === 'option' ? { value: '' } : ctx.catalog.tags[tag].parents?.includes('map') && block.parts?.[0]?.attrs.data ? { data: block.parts[0].attrs.data } : {})
  const summary = (p: Part) => { const v = strings(p.attrs.metric)[0] ?? strings(p.attrs.y)[0] ?? strings(p.attrs.value)[0] ?? strings(p.attrs.label)[0]; return v ? (/^\w+$/.test(v) ? pretty(v) : v) : 'not set yet' }
  return (
    <div className="field">
      {parts.map((p, i) => (
        <div className="cb-part" key={i}>
          <div className="row"><button className="cb-part-name" aria-expanded={open === i} onClick={() => setOpen(open === i ? -1 : i)}><span className="sub">{tagName(p.tag)}</span> {summary(p)}</button>
            <button className="icon" disabled={i === 0} aria-label={`Move ${tagName(p.tag)} ${i + 1} up`} onClick={() => move(i, -1)}>↑</button>
            <button className="icon" disabled={i === parts.length - 1} aria-label={`Move ${tagName(p.tag)} ${i + 1} down`} onClick={() => move(i, 1)}>↓</button>
            <button className="icon" aria-label={`Remove ${tagName(p.tag)} ${i + 1}`} onClick={() => { onChange(parts.filter((_, j) => j !== i)); setOpen(-1) }}>✕</button></div>
          {open === i && <PartForm ctx={ctx} part={p} all={parts} source={source} onChange={(a) => onChange(parts.map((x, j) => (j === i ? { ...x, attrs: a } : x)))} />}
        </div>
      ))}
      <div className="chip-row">{kinds.map((k) => <button key={k} className="chip" onClick={() => { onChange([...parts, { tag: k, attrs: first(k) }]); setOpen(parts.length) }}>+ {tagName(k)}</button>)}</div>
    </div>
  )
}
function PartForm({ ctx, part, all, source, onChange }: { ctx: Ctx; part: Part; all: Part[]; source: Source; onChange: (a: Attrs) => void }) {
  const own = !!attribute(ctx.catalog.tags[part.tag], 'data')
  const mine = own ? sourceOf(part.attrs) : source
  return (
    <div className="cb-inner">
      {own && <SourcePicker ctx={ctx} source={mine} metricsOk={part.tag !== 'point_layer' && part.tag !== 'heatmap_layer'} onChange={(s) => onChange({ ...part.attrs, data: dataOf(s) })} />}
      <Tagged ctx={ctx} tag={part.tag} attrs={part.attrs} parts={own ? undefined : all} onChange={onChange} source={mine} inside />
    </div>
  )
}

/** A filter for viewers: which charts follow it, and for a search or a switch, what it looks for in them. */
function FollowForm({ ctx, block, source, follow, onFollow, path, onName }: { onName: (label: string) => void; ctx: Ctx; block: Block; source: Source; follow: Follow; onFollow: (f: Follow) => void; path: Path | null }) {
  const as = followsAs(block.tag!), id = String(block.attrs?.id ?? '')
  const choices = useChoices(ctx, source, [])
  const can = [...walk(ctx.blocks)].filter(([p, b]) => b.kind === 'tag' && b.attrs && String(p) !== String(path) && !ctx.catalog.tags[b.tag!]?.input && attribute(ctx.catalog.tags[b.tag!], as)
    && (as !== 'date_grain' || b.attrs.date_grain !== undefined || SLOTS[b.tag!]?.dims[0]?.grain))
  const on = (p: Path) => follow.paths.some((x) => String(x) === String(p))
  const condition = readCondition(/^\(\{\{\w+\}\} = false or (.*)\)$/s.exec(follow.where ?? '')?.[1] ?? '') ?? { field: '', op: '=', value: '' }
  const [draft, setDraft] = useState(condition)
  const field = /^(\w+) ilike/.exec(follow.where ?? '')?.[1] ?? ''
  const columns = choices.filter((c) => !c.time && !c.number)
  const setSwitch = (c: typeof draft) => { setDraft(c); if (c.field) onName(`${pretty(c.field)} ${OPS.find(([v]) => v === c.op)?.[1]} ${c.value}`.trim()); onFollow({ ...follow, where: c.field && (c.value.trim() || c.op.startsWith('is ')) ? `({{${id}}} = false or ${writeCondition(c, choices.find((x) => x.name === c.field)?.number ?? false)})` : undefined }) }
  return (
    <>
      {block.tag === 'text_input' && <div className="field"><label>Search in</label><select aria-label="Search in" value={field} onChange={(e) => { if (e.target.value) onName(`Search ${pretty(e.target.value).toLowerCase()}`); onFollow({ ...follow, where: e.target.value ? `${e.target.value} ilike '%{{${id}}}%'` : undefined }) }}><option value="">Pick a column</option>{(columns.length ? columns : choices).map((c) => <option key={c.name} value={c.name}>{c.label}</option>)}</select></div>}
      {block.tag === 'toggle' && <div className="field"><label>When it is on, only show</label><div className="row cb-line">
        <select aria-label="Switch field" value={draft.field} onChange={(e) => setSwitch({ ...draft, field: e.target.value })}><option value="">Field</option>{choices.map((c) => <option key={c.name} value={c.name}>{c.label}</option>)}</select>
        <select aria-label="Switch condition" value={draft.op} onChange={(e) => setSwitch({ ...draft, op: e.target.value })}>{OPS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
        {!draft.op.startsWith('is ') && <input aria-label="Switch value" value={draft.value} placeholder="Value" onChange={(e) => setSwitch({ ...draft, value: e.target.value })} />}</div></div>}
      <div className="field"><label>Charts that follow it</label>
        {!can.length && <p className="sub">No chart in this report can follow it yet. Add one, then pick this filter there.</p>}
        {can.map(([p, b]) => {
          const { type, name } = blockLabel(b), other = as === 'filters' || as === 'where' ? !sameSource(sourceOf(b.attrs, b.parts), source) : false
          return <label key={String(p)} className="cb-check"><input type="checkbox" checked={on(p)} onChange={(e) => onFollow({ ...follow, paths: e.target.checked ? [...follow.paths, p] : follow.paths.filter((x) => String(x) !== String(p)) })} /> <span><span className="sub">{type}</span> {name}{other && <span className="sub"> · other data</span>}</span></label>
        })}
      </div>
    </>
  )
}

export default function BlockForm({ ctx, block, onChange, follow, onFollow, path }: {
  ctx: Ctx; block: Block; onChange: (b: Block) => void; follow: Follow | null; onFollow: (f: Follow) => void; path: Path | null
}) {
  const [auto, setAuto] = useState('')
  const [tried, setTried] = useState<{ from: Block; made: Block } | null>(null)
  const t = ctx.catalog.tags[block.tag ?? '']
  const attrs = block.attrs ?? {}
  const hasData = !!attribute(t, 'data')
  // A date range, a search and a switch have no data of their own: they borrow the columns of what follows them
  const common = useMemo(() => { const all = [...walk(ctx.blocks)].map(([, b]) => (b.kind === 'tag' && !ctx.catalog.tags[b.tag!]?.input ? sourceOf(b.attrs, b.parts) : null)).filter((s): s is NonNullable<Source> => !!s)
    return all.sort((a, b) => all.filter((x) => sameSource(x, b)).length - all.filter((x) => sameSource(x, a)).length)[0] ?? null }, [ctx])
  const [borrowed, setBorrowed] = useState<Source>(() => { const p = follow?.paths[0]; const b = p && [...walk(ctx.blocks)].find(([x]) => String(x) === String(p))?.[1]; return (b && sourceOf(b.attrs, b.parts)) || common })
  const source = hasData || !t?.input ? sourceOf(attrs, block.parts) : borrowed
  if (block.kind === 'text' || block.kind === 'raw') return (
    <div className="field"><label htmlFor="cb-text">{block.kind === 'raw' ? 'This block as text' : 'Text'}</label>
      <textarea id="cb-text" className={block.kind === 'raw' ? 'mono' : undefined} rows={12} value={block.text ?? ''} placeholder={'## A heading\n\nSome text, with **bold** and [links](https://example.com).'} onChange={(e) => onChange({ ...block, text: e.target.value })} />
      {block.kind === 'text' && <div className="sub">Markdown. Start a line with # for a heading.</div>}</div>
  )
  if (block.kind === 'sql') return (
    <>
      <div className="field"><label htmlFor="cb-qname">Name</label><input id="cb-qname" className="mono" value={block.name ?? ''} placeholder="top_customers" onChange={(e) => onChange({ ...block, name: e.target.value.replace(/\W/g, '_') })} /></div>
      <div className="field"><label htmlFor="cb-qtext">SQL</label><textarea id="cb-qtext" className="mono" rows={12} value={block.text ?? ''} placeholder={'select status, sum(amount) as revenue\nfrom dbt.orders\ngroup by 1'} onChange={(e) => onChange({ ...block, text: e.target.value })} />
        <div className="sub">Write dbt.model_name for a model and semantic.metrics for dbt metrics. A query does not show by itself: charts and tables can read it.</div></div>
    </>
  )
  if (!t) return null
  const put = (a: Attrs, parts = block.parts) => onChange({ ...block, attrs: a, parts })
  const setSource = (s: Source) => {
    // other data means other columns: only the look stays
    const a = Object.fromEntries(Object.entries(attrs).filter(([k]) => !['metric', 'data', 'where', 'filters', 'date_range', 'order', 'having', 'tooltip_fields', 'x_axis_options', 'label_column', 'stacked', 'cross_filter_columns'].includes(k)
      && !(SLOTS[block.tag!]?.dims ?? []).some((d) => d.attr === k || d.grain === k) && !(SLOTS[block.tag!]?.vals ?? []).some((v) => v.attr === k)))
    const parts = (block.parts ?? []).filter((p) => p.attrs.data !== undefined || p.tag === 'option').map((p) => p)
    put({ data: s?.from === 'model' && !s.name ? 'dbt.' : dataOf(s), ...a }, parts)
  }
  const cut = attrs.data === 'dbt.' // "A model", none picked yet
  const isChart = CHART_TYPES.includes(block.tag!)
  const kinds = partHolders(ctx.catalog, block.tag!)
  // Trying types one after the other starts from what was there first, so a type with fewer fields does not lose the others
  const setType = (to: string) => {
    const from = tried && tried.made === block ? tried.from : block
    const made = convert(ctx.catalog, from, to)
    setTried({ from, made })
    onChange(made)
  }
  // A search and a switch are called after what they look for, until the person names them
  const nameIt = (label: string) => { const k = block.tag === 'toggle' ? 'label' : 'title'; if (!attrs[k] || attrs[k] === auto) { setAuto(label); put({ ...attrs, [k]: label }) } }
  const core = ['table', 'combo_chart', 'map'].includes(block.tag!) // made of its parts
  const partsForm = <Parts ctx={ctx} block={block} source={source} onChange={(parts) => put(block.tag === 'combo_chart' && source?.from === 'metric' && parts.some((p) => p.attrs.metric) ? Object.fromEntries(Object.entries(attrs).filter(([k, v]) => k !== 'data' || v !== METRICS)) : attrs, parts)} />
  const setInput = (a: Attrs) => {
    // Name and title follow the column until the person writes their own
    const before = String(attrs.value_column ?? ''), now = String(a.value_column ?? '')
    if (t.input && now && now !== before) {
      const taken = ctx.filters.map((f) => f.id).filter((x) => x !== attrs.id || path === null)
      if (!attrs.id || /^filter\d*$/.test(String(attrs.id)) || attrs.id === slug(before.split('__').pop() ?? '')) { let id = slug(now.split('__').pop()!); for (let i = 2; taken.includes(id); i++) id = `${slug(now.split('__').pop()!)}_${i}`; if (path === null) a = { ...a, id } }
      if (attribute(t, 'title') && (!attrs.title || attrs.title === pretty(before))) a = { ...a, title: pretty(now) }
    }
    put(a)
  }
  return (
    <>
      {isChart && <div className="field"><label htmlFor="cb-type">Type</label><select id="cb-type" value={block.tag} onChange={(e) => setType(e.target.value)}>{CHART_TYPES.map((x) => <option key={x} value={x}>{tagName(x)}</option>)}</select></div>}
      {!t.input && <p className="sub cb-about">{t.help}</p>}
      {block.tag === 'tabs' && path === null && <div className="field"><label htmlFor="cb-names">Names of the tabs</label><input id="cb-names" value={(block.names ?? []).join(',')} placeholder="First, Second" onChange={(e) => onChange({ ...block, names: e.target.value.split(',') })} /></div>}
      {block.tag === 'accordion' && path === null && <div className="field"><label htmlFor="cb-names">Names of the sections</label><input id="cb-names" value={(block.names ?? []).join(',')} placeholder="First, Second" onChange={(e) => onChange({ ...block, names: e.target.value.split(',') })} /></div>}
      {hasData && <SourcePicker ctx={ctx} source={cut ? { from: 'model', name: '' } : source} onChange={setSource} metricsOk={!['histogram', 'table_filter', 'dimension_grid', 'slider'].includes(block.tag!)} />}
      {!hasData && t.input && ['range_calendar', 'period_selector', 'text_input', 'toggle'].includes(block.tag!) && <SourcePicker ctx={ctx} source={borrowed} onChange={(s) => { setBorrowed(s); if (attrs.value_column) { const n = { ...attrs }; delete n.value_column; put(n) } }} />}
      {(source || !hasData) && !cut && <>
        {kinds.length > 0 && core && partsForm}
        <Tagged ctx={ctx} tag={block.tag!} attrs={attrs} parts={block.parts} onChange={t.input ? setInput : put} source={source} />
        {kinds.length > 0 && !core && <details className="cb-more" open={!!block.parts?.length || undefined}><summary>{kinds.includes('option') ? 'Choices of your own' : 'Lines and marks'}</summary>{partsForm}</details>}
        {t.input && follow && <FollowForm ctx={ctx} block={block} source={source} follow={follow} onFollow={onFollow} path={path} onName={nameIt} />}
        {attribute(t, 'id') && <div className="field"><label htmlFor="cb-id">Name in the file</label><input id="cb-id" className="mono" value={String(attrs.id ?? '')} onChange={(e) => put({ ...attrs, id: e.target.value.replace(/\W/g, '_') })} /><div className="sub">Queries can use it as {'{{'}{String(attrs.id || 'name')}{'}}'}.</div></div>}
      </>}
      {t.body && <div className="field"><label htmlFor="cb-body">Code</label><textarea id="cb-body" className="mono" rows={16} spellCheck={false} value={block.body ?? ''} onChange={(e) => onChange({ ...block, body: e.target.value })} />
        <div className="sub">Runs in a closed-off frame: it can read this report's data, but not Eltmo or the sign-in of the viewer.</div></div>}
    </>
  )
}
export type { Ctx }
