import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, getEnv } from '../api'
import { useSession } from '../components/auth'
import { plainText } from '../components/Markdown'
import { TermList } from '../components/Terms'
import { Empty, ErrorBox, fmtSecs, useApi, Loading } from '../components/common'
import { ifConfirmed } from '../components/confirm'
import ExplorePicture, { ExploreNumbers, usePicture } from '../components/explore/ExplorePicture'
import ExploreTable from '../components/explore/ExploreTable'
import FilterEditor from '../components/explore/FilterEditor'
import { useDrag, type Over } from '../components/explore/drag'
import {
  EMPTY, Fields, TIME, complete, daysOf, keyOf, newFilter, place, runnable, sayDay, sayField, sayFilter, toCsv, without,
  type Catalog, type ChartType, type FieldRef, type Filter, type Result, type Saved, type Shelf, type Spec,
} from '../components/explore/model'
import Icon from '../components/Icon'
import { ActionBar } from '../components/ui'
import { AiAsk, AiHow, AiNote, useAi, useAsk } from '../components/ai'

type Dragged = { name: string; from?: { shelf: Shelf; i: number } }
type Editing = { index: number | null; draft: Filter } // null: a filter that is not there yet
const SHELVES: { shelf: Shelf; label: string; hint: string }[] = [
  { shelf: 'values', label: 'Values', hint: 'Numbers to show' }, { shelf: 'rows', label: 'Rows', hint: 'A line for each' },
  { shelf: 'columns', label: 'Columns', hint: 'Side by side' }, { shelf: 'filters', label: 'Filters', hint: 'Show only some' },
]
const CHARTS: [ChartType, string][] = [['line', 'Line'], ['area', 'Area'], ['column', 'Columns'], ['stacked', 'Stacked'], ['bar', 'Bars'], ['none', 'No chart']]
const LIMITS = [100, 500, 1000, 5000]
const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}` }
/** What the numbers depend on; the kind of chart does not ask again. */
const question = (s: Spec) => JSON.stringify([s.rows.map(keyOf), s.columns.map(keyOf), s.values, s.filters.map((f) => [f.field, f.op, f.values ?? [], f.n, f.unit]), s.sort && [s.sort.by, s.sort.desc], s.limit, s.totals])

function Overlay({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-label={title} onClick={onClose} onKeyDown={(e) => { if (e.key === 'Escape') onClose() }}>
      <div className="xp-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="spread"><h2>{title}</h2><button className="ghost" aria-label="Close" onClick={onClose}><Icon name="x" size={14} /></button></div>
        {children}
      </div>
    </div>
  )
}

/** The same question for tools that can call a URL. */
function ApiPanel({ base, spec, periods }: { base: string; spec: Spec; periods: Result['periods'] }) {
  const p = new URLSearchParams(), left: string[] = []
  p.set('metrics', spec.values.join(','))
  const dims = [...spec.rows, ...spec.columns].map(keyOf)
  if (dims.length) p.set('group_by', dims.join(','))
  spec.filters.forEach((f, i) => {
    const v = (f.values ?? []).map(String), said = periods[i]
    if (f.field === TIME && said && !p.has('start') && !p.has('end')) { if (said[0]) p.set('start', said[0]); if (said[1]) p.set('end', said[1]) }
    else if (said || spec.values.includes(f.field) || v.some((x) => x.includes(',') || x.includes('%')) || (f.values ?? []).includes(null)) left.push(f.field)
    else if (f.op === 'is' || f.op === 'is_not') p.append('filter', `${f.field}:${v.length > 1 ? (f.op === 'is' ? 'in' : 'not in') : f.op === 'is' ? '=' : '!='}:${v.join(',')}`)
    else if (['>', '>=', '<', '<='].includes(f.op)) p.append('filter', `${f.field}:${f.op}:${v[0]}`)
    else left.push(f.field)
  })
  p.set('limit', String(spec.limit)); p.set('format', 'csv')
  const url = `${window.location.origin}${base}/sl/query?${p.toString()}`
  const env = getEnv(base.split('/').pop())
  const curl = `curl -H "Authorization: Bearer $ELTMO_TOKEN"${env ? ` -H "X-Eltmo-Environment: ${env}"` : ''} '${url}'`
  return (
    <div className="stack">
      <p className="sub" style={{ margin: 0 }}>Load these numbers from Excel, Power BI, Python or any tool that can call a web address. Create an API token under your profile and send it as <code>Authorization: Bearer …</code>.</p>
      {!spec.values.length ? <p className="notice">Add a metric first.</p> : ([['Web address (CSV)', url], ['curl', curl]] as const).map(([label, text]) => (
        <div key={label}>
          <div className="spread"><b>{label}</b><button className="sm" onClick={() => navigator.clipboard?.writeText(text)}>Copy</button></div>
          <pre className="code">{text}</pre>
        </div>
      ))}
      {left.length > 0 && <p className="notice">A web address cannot hold the filter on {left.join(', ')}. It is left out.</p>}
    </div>
  )
}

function ToReport({ base, projectId, spec, chart, name, onClose }: { base: string; projectId: string; spec: Spec; chart: string; name: string; onClose: () => void }) {
  const { data, error: listError } = useApi<{ pages: { slug: string; path: string; title: string }[] }>(`${base}/reports`)
  const [report, setReport] = useState<string | null>(null)
  const [title, setTitle] = useState(name)
  const [newTitle, setNewTitle] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const pages = data?.pages ?? [], to = report ?? pages[0]?.slug ?? ''
  const add = async () => {
    setBusy(true); setError(null)
    try { setDone((await api.post<{ slug: string }>(`${base}/metrics/explore/report`, { spec, chart, title, report: to, new_title: newTitle, today: today() })).slug) }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <Overlay title="Add to a report" onClose={onClose}>
      <ErrorBox error={error ?? listError} />
      {done ? (
        <>
          <p>Added. The report asks for the numbers itself, so it stays up to date.</p>
          <Link className="btn primary" to={`/p/${projectId}/reports?report=${encodeURIComponent(`/${done}`)}`}>Open the report</Link>
        </>
      ) : data && (
        <>
          <div className="field"><label htmlFor="xp-report">Report</label>
            <select id="xp-report" value={to} onChange={(e) => setReport(e.target.value)}>{pages.map((p) => <option key={p.slug} value={p.slug}>{p.title}</option>)}<option value="">A new report</option></select></div>
          {!to && <div className="field"><label htmlFor="xp-new">Name of the new report</label><input id="xp-new" autoFocus value={newTitle} onChange={(e) => setNewTitle(e.target.value)} /></div>}
          <div className="field"><label htmlFor="xp-title">Title above it</label><input id="xp-title" value={title} onChange={(e) => setTitle(e.target.value)} /></div>
          <p className="hint">This changes the report in your Development branch. Send it on from Deploy, like any other change.</p>
          <button className="primary" disabled={busy || (!to && !newTitle.trim())} onClick={add}>{busy ? 'Adding…' : 'Add'}</button>
        </>
      )}
    </Overlay>
  )
}

/** Which groups of fields are folded away, remembered for the project. */
function useFolded(projectId: string) {
  const key = `eltmo-explore-folded:${projectId}`
  const [folded, setFolded] = useState<string[]>(() => { try { const v = JSON.parse(localStorage.getItem(key) ?? '[]'); return Array.isArray(v) ? v : [] } catch { return [] } })
  const set = (next: string[]) => { setFolded(next); localStorage.setItem(key, JSON.stringify(next)) }
  return [folded, set] as const
}

export default function Explore() {
  const { projectId = '' } = useParams()
  const base = `/api/projects/${projectId}`
  const { user, can } = useSession()
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  // Opened from a report: a new chart for it (`into` names the row or tab), or one of its charts (`path`) to change
  const forReport = params.get('report'), path = params.get('path') ?? '', into = params.get('into') ?? ''
  const [chartTitle, setChartTitle] = useState(params.get('title') ?? '')
  const { data: listed } = useApi<{ pages: { slug: string; title: string }[] }>(forReport ? `${base}/reports` : null)
  const reportName = listed?.pages.find((p) => p.slug === forReport)?.title ?? forReport
  const backTo = `/p/${projectId}/reports?${new URLSearchParams({ report: `/${forReport}`, edit: '1' })}`
  const [folded, setFolded] = useFolded(projectId)
  const [hidden, setHidden] = useState(() => localStorage.getItem('eltmo-explore-fields') === 'off') // the whole list, on a wide screen
  const showFields = (on: boolean) => { setHidden(!on); localStorage.setItem('eltmo-explore-fields', on ? 'on' : 'off') }
  const { data: cat, error, reload } = useApi<Catalog>(`${base}/metrics/explore`)
  const fields = useMemo(() => (cat ? new Fields(cat) : null), [cat])

  // The address holds the whole description: Back undoes a step, and a copied link opens the same thing
  const q = params.get('q') ?? ''
  const raw = useMemo(() => { try { return q ? JSON.parse(q) : null } catch { return null } }, [q])
  const old = !!raw && typeof raw === 'object' && 'metrics' in raw // a link of the earlier Metrics page: the server reads it
  const spec: Spec = useMemo(() => (raw && !old ? { ...EMPTY, ...raw } : EMPTY), [raw, old])
  const savedId = Number(params.get('saved')) || null
  const go = useCallback((next: Spec, opts: { saved?: number | null; replace?: boolean } = {}) => setParams((p) => {
    const n = new URLSearchParams(p)
    if (runnable(next) || next.rows.length || next.columns.length || next.filters.length) n.set('q', JSON.stringify(next)); else n.delete('q')
    if (opts.saved === null) n.delete('saved'); else if (opts.saved) n.set('saved', String(opts.saved))
    return n
  }, { replace: opts.replace }), [setParams])

  const autoKey = 'eltmo-explore-auto'
  const [auto, setAuto] = useState(() => localStorage.getItem(autoKey) !== 'off')
  const [result, setResult] = useState<Result | null>(null)
  const [asked, setAsked] = useState('') // the question the result, or the error, answers
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [view, setView] = useState<'table' | 'sql' | 'api'>('table')
  const [search, setSearch] = useState('')
  const [sheet, setSheet] = useState(false) // the fields, on a phone
  const [clash, setClash] = useState<string | null>(null)
  const [menu, setMenu] = useState<string | null>(null) // the open chip
  const [editing, setEditing] = useState<Editing | null>(null)
  const [dialog, setDialog] = useState<'open' | 'save' | 'report' | null>(null)
  const [name, setName] = useState('')
  const [saveError, setSaveError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const ready = old || runnable(spec), wanted = ready ? (old ? q : question(spec)) : ''
  const latest = useRef(0)
  const ask = useCallback(async () => {
    const mine = ++latest.current
    setBusy(true)
    try {
      const got = await api.post<Result>(`${base}/metrics/explore`, { spec: old ? raw : spec, today: today() })
      if (mine !== latest.current) return
      setResult(got); setErr(null); setAsked(old ? question(got.spec) : wanted)
      if (old) go(got.spec, { replace: true })
    } catch (e) {
      if (mine !== latest.current) return
      setErr((e as Error).message); setResult(null); setAsked(wanted)
    } finally { if (mine === latest.current) setBusy(false) }
  }, [base, old, raw, spec, wanted, go])
  const available = !!cat?.available
  useEffect(() => {
    if (!wanted) { latest.current++; setBusy(false); setResult(null); setErr(null); setAsked(''); return }
    if (!available || asked === wanted || (!auto && asked)) return
    const timer = setTimeout(() => void ask(), 150)
    return () => clearTimeout(timer)
  }, [wanted, asked, auto, available, ask])
  const stale = !!wanted && asked !== wanted

  // -- filters: a draft until it is applied, so that a half-filled one asks nothing
  const applyFilter = (e: Editing | null = editing) => {
    setEditing(null)
    if (!e || !fields || !complete(e.draft, fields)) return
    const filters = [...spec.filters]
    if (e.index === null) filters.push(e.draft)
    else if (JSON.stringify(filters[e.index]) === JSON.stringify(e.draft)) return
    else filters[e.index] = e.draft
    go({ ...spec, filters })
  }
  const startFilter = (field: string) => { if (!fields) return; setMenu(null); setSheet(false); setEditing({ index: null, draft: newFilter(field, fields) }) }
  const removeFilter = (i: number | null) => { setEditing(null); if (i !== null) go(without(spec, 'filters', i)) }

  // -- a question in words: the AI picks metrics and fields, and the page asks for the numbers as always
  const ai = useAi(projectId)
  const words = useAsk<{ spec?: Spec; says?: string; cannot?: string }>()
  const [wordsText, setWordsText] = useState('')
  const askWords = async () => {
    const got = await words.ask(`${base}/ai/explore`, { question: wordsText, today: today() })
    if (got?.spec) { setMenu(null); setEditing(null); setClash(null); go({ ...EMPTY, ...got.spec }, { saved: null }) }
  }

  const closing = useRef<() => void>(() => {})
  useEffect(() => { closing.current = () => { setMenu(null); applyFilter() } })
  const anyOpen = !!menu || !!editing
  useEffect(() => {
    if (!anyOpen) return
    const down = (e: PointerEvent) => { if (!(e.target as HTMLElement).closest?.('.xp-pop')) closing.current() }
    const key = (e: KeyboardEvent) => { if (e.key === 'Escape') { setMenu(null); setEditing(null) } }
    document.addEventListener('pointerdown', down, true)
    document.addEventListener('keydown', key)
    return () => { document.removeEventListener('pointerdown', down, true); document.removeEventListener('keydown', key) }
  }, [anyOpen])

  // -- fields: tap to add or take out, drag to a place
  const used = (n: string) => spec.values.includes(n) || [...spec.rows, ...spec.columns].some((f) => f.name === n)
  const tap = (n: string) => {
    if (!fields) return
    if (used(n)) { setClash(null); go({ ...EMPTY, ...spec, values: spec.values.filter((v) => v !== n), rows: spec.rows.filter((f) => f.name !== n), columns: spec.columns.filter((f) => f.name !== n), sort: spec.sort && (spec.sort.by === n || spec.sort.by.startsWith(`${n}__`)) ? null : spec.sort }); return }
    const why = fields.clash(n, spec)
    setClash(why)
    if (!why) go(place(spec, fields, n, fields.isMetric(n) ? 'values' : 'rows'))
  }
  const onDrop = (d: Dragged, over: Over | null) => {
    if (!fields || !over) return
    if (over.drop === 'fields') { if (d.from) go(without(spec, d.from.shelf, d.from.i)); return }
    const shelf = over.drop as Shelf
    if (!d.from) { const why = fields.clash(d.name, spec); setClash(why); if (why) return }
    if (shelf === 'filters') {
      if (d.from?.shelf === 'filters') { const filters = [...spec.filters]; const [f] = filters.splice(d.from.i, 1); filters.splice(over.at > d.from.i ? over.at - 1 : over.at, 0, f); go({ ...spec, filters }) }
      else startFilter(d.name)
      return
    }
    const ref = d.from && (d.from.shelf === 'rows' || d.from.shelf === 'columns') ? spec[d.from.shelf][d.from.i] : undefined
    const next = place(spec, fields, d.name, shelf, over.at, ref?.grain)
    if (JSON.stringify(next) !== JSON.stringify(spec)) go(next)
  }
  const { active, start, ghost } = useDrag<Dragged>(onDrop)
  // Where the thing being dragged would land
  const lands = (shelf: Shelf) => !!active?.over && !!fields && active.over.drop !== 'fields' && (active.over.drop === 'filters' ? shelf === 'filters'
    : fields.isMetric(active.item.name) ? shelf === 'values' : shelf === (active.over.drop === 'values' ? 'rows' : active.over.drop))

  const saved = cat?.explorations.find((e) => e.id === savedId)
  const mine = (e: Saved) => e.created_by === user.username || can('admin')
  const maySave = can('viewer')
  const openSaved = (s: Spec, id: number | null) => { setDialog(null); setClash(null); go({ ...EMPTY, ...s }, { saved: id }) }
  const save = async (over: boolean) => {
    setSaving(true); setSaveError(null)
    try {
      const body = { name: name.trim(), spec }
      const made = over && saved ? await api.put<Saved>(`/api/metric-explorations/${saved.id}`, body) : await api.post<Saved>(`${base}/metrics/explorations`, body)
      await reload()
      go(spec, { saved: made.id, replace: true })
      setDialog(null)
    } catch (e) { setSaveError((e as Error).message) } finally { setSaving(false) }
  }
  const remove = (e: Saved) => ifConfirmed(`Delete the saved exploration ${e.name}? It goes for everyone.`, async () => {
    try { await api.del(`/api/metric-explorations/${e.id}`); if (savedId === e.id) go(spec, { saved: null, replace: true }); await reload() } catch (x) { setSaveError((x as Error).message) }
  }, 'Delete')

  // -- the picture
  const pic = usePicture(result, fields, spec.chart)
  const { shown: shownPlots, chart, split, mayJoin, together } = pic

  const putInReport = async (chart: string) => {
    setSaving(true); setSaveError(null)
    const steps = (s: string) => (s ? s.split('.').map(Number) : [])
    try {
      const { before } = await api.post<{ before: string }>(`${base}/metrics/explore/report`, { spec: { ...spec, chart: { ...spec.chart, together } }, chart, title: chartTitle, report: forReport, into: steps(into), path: steps(path), mark: params.get('mark') ?? '', today: today() })
      navigate(backTo, { state: { undo: before } })
    } catch (e) { setSaveError((e as Error).message); setSaving(false) }
  }

  if (cat && !cat.available) {
    return (
      <>
        <div className="page-head"><div><h1>Explore</h1></div></div>
        <Empty>
          <p>{cat.problem ?? <>{cat.environment} has no dbt metrics yet.</>}</p>
          <p>{can('developer') ? <>Define semantic models and metrics in YAML, then build the project in <Link to={`/p/${projectId}/develop`}>Develop</Link>.</> : 'Once your team defines metrics in dbt, you can put them together here.'}</p>
        </Empty>
      </>
    )
  }

  const wantedText = search.trim().toLowerCase()
  const matches = (n: string, more: (string | null | undefined)[]) => !wantedText || [n, fields?.full(n), ...more].join(' ').toLowerCase().includes(wantedText)
  const entry = (n: string, about: string | null | undefined) => {
    const info = [about, ...fields!.terms(n).map((t) => `${t.name}: ${plainText(t.definition, 200)}`)].filter(Boolean).join('\n')
    const why = fields && !used(n) ? fields.clash(n, spec) : null, label = fields!.label(n), on = used(n)
    return (
      <li key={n} className={'xp-field' + (on ? ' on' : '') + (why ? ' off' : '')}>
        <button className="name" aria-pressed={on} title={why ? `${why}.` : info || undefined} onPointerDown={(e) => start(e, { name: n }, label)} onClick={() => tap(n)}>
          <Icon name={fields!.isMetric(n) ? 'trend' : fields!.isTime(n) ? 'clock' : 'list'} size={14} /><span>{label}</span>
        </button>
        <button className="icon" aria-label={`Filter by ${label}`} title={`Filter by ${label}`} disabled={!!why} onClick={() => startFilter(n)}><Icon name="filter" size={13} /></button>
      </li>
    )
  }
  const groups: [string, ReactNode[]][] = []
  if (cat && fields) {
    const metrics = [...fields.metrics].filter(([n, m]) => matches(n, [m.description, 'metric', ...fields.terms(n).map((t) => t.name)])).map(([n, m]) => entry(n, m.description))
    if (metrics.length) groups.push(['Metrics', metrics])
    if (matches(TIME, ['time when'])) groups.push(['Time', [entry(TIME, 'The date each metric is counted by')]])
    const by = new Map<string, ReactNode[]>()
    for (const [n, d] of fields.dims) if (matches(n, [d.description, fields.group(n), ...fields.terms(n).map((t) => t.name)])) by.set(fields.group(n), [...(by.get(fields.group(n)) ?? []), entry(n, d.description)])
    groups.push(...by)
  }
  const names = groups.map(([g]) => g), allFolded = names.length > 0 && names.every((g) => folded.includes(g))
  const usedIn = (g: string) => (fields ? [...new Set([...spec.values, ...[...spec.rows, ...spec.columns].map((f) => f.name)])].filter((n) => (fields.isMetric(n) ? 'Metrics' : n === TIME ? 'Time' : fields.group(n)) === g).length : 0)
  const list = (
    <div className="xp-list" data-drop="fields">
      <div className="xp-find">
        <div className="xp-search">
          <input aria-label="Search fields" placeholder="Search fields" value={search} onChange={(e) => setSearch(e.target.value)} onKeyDown={(e) => { if (e.key === 'Escape' && search) { e.stopPropagation(); setSearch('') } }} />
          {search && <button className="icon" aria-label="Clear the search" onClick={() => setSearch('')}><Icon name="x" size={12} /></button>}
        </div>
        <button className="icon xp-hide" aria-label="Hide the fields" title="Hide the fields" onClick={() => showFields(false)}><Icon name="sidebar" size={15} /></button>
      </div>
      {!wantedText && names.length > 1 && <button className="link xp-fold-all" onClick={() => setFolded(allFolded ? [] : names)}>{allFolded ? 'Expand all' : 'Collapse all'}</button>}
      {clash && <p className="notice" role="status">{clash}.</p>}
      {groups.map(([g, items]) => {
        const open = !!wantedText || !folded.includes(g), on = usedIn(g) // a search looks inside the folded ones too
        return (
          <section key={g} aria-label={g}>
            <h3>{wantedText ? g : <button className="xp-fold" aria-expanded={open} onClick={() => setFolded(open ? [...folded, g] : folded.filter((x) => x !== g))}><Icon name="chevron" size={12} />{g}{!open && <span>{on ? `${on} of ${items.length} used` : items.length}</span>}</button>}</h3>
            {open && <ul>{items}</ul>}
          </section>
        )
      })}
      {cat && !groups.length && <p className="sub">No field has that name.</p>}
    </div>
  )

  const chip = (shelf: Shelf, i: number, n: string, label: string, body: ReactNode, onOpen: () => void, open: boolean, key: string) => {
    const known = fields!.known(n), mark = lands(shelf) && active!.over!.drop === shelf && active!.over!.at === i
    return (
      <div key={key} data-item className={`xp-chip ${shelf}${open ? ' open' : ''}${known ? '' : ' gone'}${mark ? ' before' : ''}`}>
        <button className="name" aria-haspopup="true" aria-expanded={open} title={known ? undefined : 'This environment does not have it'} onPointerDown={(e) => start(e, { name: n, from: { shelf, i } }, label)} onClick={onOpen}>{label}</button>
        <button className="icon" aria-label={`Remove ${label}`} onClick={() => { setMenu(null); setEditing(null); go(without(spec, shelf, i)) }}><Icon name="x" size={11} /></button>
        {open && <div className="xp-pop" onPointerDown={(e) => e.stopPropagation()}>{body}</div>}
      </div>
    )
  }
  const fieldMenu = (shelf: 'rows' | 'columns' | 'values', i: number) => {
    const ref: FieldRef = shelf === 'values' ? { name: spec.values[i] } : spec[shelf][i], key = keyOf(ref), size = spec[shelf].length
    const act = (label: string, fn: () => void, on = false) => <button key={label} role="menuitem" className={on ? 'on' : ''} onClick={() => { setMenu(null); fn() }}>{label}{on && <Icon name="check" size={12} />}</button>
    const time = fields!.isTime(ref.name), other = shelf === 'rows' ? 'columns' : 'rows'
    const sortable = shelf !== 'columns'
    const byKey = spec.sort?.by === key ? spec.sort.desc : null
    return (
      <div role="menu">
        {shelf !== 'values' && time && <div className="seg" role="group" aria-label="Per">{fields!.grains(ref.name, spec.values).map((g) => (
          <button key={g} className={ref.grain === g ? 'on' : ''} aria-pressed={ref.grain === g} onClick={() => {
            setMenu(null)
            if (ref.grain === g || [...spec.rows, ...spec.columns].some((f) => f.name === ref.name && f.grain === g)) return
            const listed = spec[shelf].map((f, j) => (j === i ? { ...f, grain: g } : f))
            go({ ...spec, [shelf]: listed, sort: spec.sort?.by === key ? { ...spec.sort, by: `${ref.name}__${g}` } : spec.sort })
          }}>{g}</button>))}</div>}
        {sortable && act(shelf === 'values' ? 'Biggest first' : time ? 'Oldest first' : 'Sort A to Z', () => go({ ...spec, sort: { by: key, desc: shelf === 'values' } }), byKey === (shelf === 'values'))}
        {sortable && act(shelf === 'values' ? 'Smallest first' : time ? 'Newest first' : 'Sort Z to A', () => go({ ...spec, sort: { by: key, desc: shelf !== 'values' } }), byKey === (shelf !== 'values'))}
        {spec.sort?.by === key && act('Do not sort by this', () => go({ ...spec, sort: null }))}
        {shelf !== 'values' && act(`Move to ${other}`, () => go(place(spec, fields!, ref.name, other, undefined, ref.grain)))}
        {i > 0 && act('Move left', () => go(shelf === 'values' ? place(spec, fields!, ref.name, shelf, i - 1) : place(spec, fields!, ref.name, shelf, i - 1, ref.grain)))}
        {i < size - 1 && act('Move right', () => go(shelf === 'values' ? place(spec, fields!, ref.name, shelf, i + 2) : place(spec, fields!, ref.name, shelf, i + 2, ref.grain)))}
        {act('Filter by this', () => startFilter(ref.name))}
        {act('Remove', () => go(without(spec, shelf, i)))}
      </div>
    )
  }
  const filterBody = (index: number | null) => editing && fields && <FilterEditor base={base} fields={fields} draft={editing.draft} onChange={(draft) => setEditing({ index, draft })} onDone={() => applyFilter()} onRemove={() => removeFilter(index)} />
  const chips = (shelf: Shelf): ReactNode[] => {
    if (!fields) return []
    if (shelf === 'filters') {
      const made = spec.filters.map((f, i) => { const open = editing?.index === i; return chip('filters', i, f.field, sayFilter(f, fields), filterBody(i), () => (open ? applyFilter() : (setMenu(null), setEditing({ index: i, draft: f }))), open, `${f.field}${i}`) })
      if (editing?.index === null) made.push(<div key="new" className="xp-chip filters open"><span className="name">{fields.full(editing.draft.field)}…</span><div className="xp-pop">{filterBody(null)}</div></div>)
      return made
    }
    const refs: FieldRef[] = shelf === 'values' ? spec.values.map((v) => ({ name: v })) : spec[shelf]
    return refs.map((f, i) => { const id = `${shelf}-${i}`, open = menu === id; return chip(shelf, i, f.name, sayField(fields, f) + (spec.sort?.by === keyOf(f) && shelf !== 'columns' ? (spec.sort.desc ? ' ↓' : ' ↑') : ''), fieldMenu(shelf, i), () => { setEditing(null); setMenu(open ? null : id) }, open, keyOf(f)) })
  }

  const pick = (f: FieldRef, value: unknown) => {
    if (!fields) return
    const others = spec.filters.filter((x) => x.field !== f.name)
    if (!fields.isTime(f.name)) { go({ ...spec, filters: [...others, { field: f.name, op: 'is', values: [value as string] }] }); return }
    // a month opens into its days: the same field, one step finer
    const [a, b] = daysOf(value, f.grain ?? 'day'), all = fields.grains(f.name, spec.values)
    const finer = { year: 'month', quarter: 'month', month: 'day', week: 'day' }[f.grain ?? ''] ?? f.grain, grain = finer && all.includes(finer) ? finer : f.grain
    const taken = [...spec.rows, ...spec.columns].some((x) => x.name === f.name && x.grain === grain)
    const step = (x: FieldRef) => (keyOf(x) === keyOf(f) && !taken ? { ...x, grain } : x)
    go({ ...spec, rows: spec.rows.map(step), columns: spec.columns.map(step), sort: spec.sort?.by === keyOf(f) ? null : spec.sort, filters: [...others, { field: f.name, op: 'between', values: [a, b] }] })
  }
  const sortBy = (by: string) => {
    const down = by in Object.fromEntries(spec.values.map((v) => [v, 1])) // numbers start with the biggest
    go({ ...spec, sort: spec.sort?.by !== by ? { by, desc: down } : spec.sort.desc === down ? { by, desc: !down } : null })
  }
  const title = saved?.name ?? (fields && spec.values.length ? `${spec.values.map((v) => fields.label(v)).join(', ')}${spec.rows.length + spec.columns.length ? ` by ${[...spec.rows, ...spec.columns].map((f) => fields.full(f.name).toLowerCase()).join(' and ')}` : ''}`.slice(0, 80) : '')
  const download = () => {
    if (!result || !fields) return
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob(['\ufeff' + toCsv(result, fields)], { type: 'text/csv' }))
    a.download = `${title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'explore'}.csv`
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 1000)
  }
  const words_used = fields ? [...new Set([...spec.values, ...[...spec.rows, ...spec.columns].map((f) => f.name), ...spec.filters.map((f) => f.field)])].flatMap((n) => fields.terms(n)) : []
  const terms = words_used.filter((t, i) => words_used.findIndex((x) => x.id === t.id) === i)
  const starters = fields && !q ? [...fields.metrics.values()].slice(0, 4) : []

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{forReport ? (path ? 'Change a chart' : 'Add a chart') : 'Explore'}</h1>
          <div className="sub">{forReport ? <>In the report <b>{reportName}</b>{cat ? <>, on <b>{cat.environment}</b> data</> : ''}.</> : saved ? <><b>{saved.name}</b>{saved.spec && question(saved.spec) !== question(spec) ? ' (changed)' : ''}</> : <>Put your dbt metrics together{cat ? <>, on <b>{cat.environment}</b> data</> : ''}.</>}</div>
        </div>
        <ActionBar>
          {forReport && <button className="primary" disabled={saving || !cat?.reports || !spec.values.length || !result || stale} onClick={() => void putInReport(chart === 'none' ? 'table' : chart)}>{saving ? 'Saving…' : path ? 'Save to report' : 'Add to report'}</button>}
          {forReport && <Link className="btn" to={backTo}>Cancel</Link>}
          {!!q && !path && <button onClick={() => { setClash(null); go(EMPTY, { saved: null }) }}>Start over</button>}
          {!!cat && (cat.explorations.length > 0 || cat.saved_queries.length > 0) && <button onClick={() => { setSaveError(null); setDialog('open') }}>Open saved</button>}
          {!forReport && cat?.reports && can('developer') && spec.values.length > 0 && result && <button onClick={() => setDialog('report')}>Add to report</button>}
          {maySave && ready && !old && !forReport && <button className="primary" onClick={() => { setName(title); setSaveError(null); setDialog('save') }}>Save</button>}
        </ActionBar>
      </div>
      <ErrorBox error={error} />
      {forReport && <ErrorBox error={dialog ? null : saveError} />}
      {forReport && cat && !cat.reports && <div className="notice">Reports are changed in Development. Switch to it at the top to put this chart in the report.</div>}
      <div className={'xp' + (active ? ' dragging' : '') + (hidden ? ' folded' : '')}>
        <button className="xp-show" aria-label="Show the fields" title="Show the fields" onClick={() => showFields(true)}><Icon name="sidebar" size={15} /></button>
        <aside className={'xp-side' + (sheet ? ' show' : '')} onClick={(e) => { if (e.target === e.currentTarget) setSheet(false) }}>
          <div className="panel">
            <div className="xp-sheet-head"><b>Tap to add</b><button className="primary" onClick={() => setSheet(false)}>Done</button></div>
            {list}
          </div>
        </aside>
        <div className="xp-main">
          {forReport && (
            <div className="panel xp-title">
              <label htmlFor="xp-chart-title">Title</label>
              <input id="xp-chart-title" maxLength={120} value={chartTitle} placeholder={spec.values.length && fields ? spec.values.map((v) => fields.label(v)).join(', ') : 'Named after the metric'} onChange={(e) => setChartTitle(e.target.value)} />
              {spec.values.length > 0 && result && <span className="hint">{!result.spec.rows.length && !result.spec.columns.length ? 'The report gets the number.' : chart === 'none' || result.spec.rows.length + result.spec.columns.length > 2 ? 'The report gets the table.' : 'The report gets the chart. For the table, pick No chart.'}</span>}
            </div>
          )}
          {ai?.features.explore && cat && (
            <div className="panel xp-words">
              <AiAsk label="Ask in your own words" placeholder="Ask in your own words, like: revenue per month this year" button="Ask" busy={words.busy} value={wordsText} onChange={setWordsText} onAsk={() => void askWords()} />
              <ErrorBox error={words.error} />
              {words.done && <p className="sub" role="status">{words.done.cannot ?? <>{words.done.says} <AiNote ai={ai} /></>}</p>}
              <AiHow how={words.how} />
            </div>
          )}
          <div className="panel xp-shelves">
            {SHELVES.map(({ shelf, label, hint }) => {
              const made = chips(shelf), end = lands(shelf) && (active!.over!.drop !== shelf || active!.over!.at >= made.length)
              return (
                <div key={shelf} className={'xp-shelf' + (lands(shelf) ? ' over' : '')} data-drop={shelf} role="group" aria-label={label}>
                  <span className="xp-shelf-name">{label}</span>
                  <div className="xp-chips">{made}{end && <span className="xp-mark" />}{!made.length && !end && <span className="sub">{hint}</span>}</div>
                </div>
              )
            })}
            <button className="xp-add" onClick={() => { setClash(null); setSheet(true) }}><Icon name="plus" size={14} /> Add fields</button>
          </div>

          <ErrorBox error={err} />
          {!cat && !error && <Loading />}
          {cat && !ready && !err && (
            <div className="panel xp-start">
              <h2>{spec.rows.length || spec.filters.length ? 'Add a metric to see numbers' : 'Start with a metric'}</h2>
              <p className="sub xp-drag-tip">Drag fields to the shelves above, or click them. Fields that do not go together turn grey.</p>
              {starters.length > 0 && <div className="chip-row">{starters.map((m) => <button key={m.name} onClick={() => go({ ...spec, values: [m.name.toLowerCase()], rows: [{ name: TIME, grain: fields!.grains(TIME, [m.name.toLowerCase()]).includes('month') ? 'month' : fields!.grains(TIME, [m.name.toLowerCase()])[0] }] })}>{m.label} by month</button>)}</div>}
            </div>
          )}
          {terms.length > 0 && (
            <details className="panel terms-used">
              <summary>What these words mean ({terms.map((t) => t.name).join(', ')})</summary>
              <TermList projectId={projectId} terms={terms} />
            </details>
          )}
          {ready && !result && !err && <div className="panel"><Empty>Asking…</Empty></div>}

          {result && fields && (
            <div className={stale || busy ? 'xp-result stale' : 'xp-result'} aria-busy={busy}>
              {stale && !auto && <div className="notice spread"><span>You changed something since these numbers.</span><button className="primary sm" disabled={busy} onClick={() => void ask()}>{busy ? 'Updating…' : 'Update'}</button></div>}
              {result.masked.length > 0 && <div className="notice">Hidden because it is sensitive: {result.masked.map((m) => fields.full(m)).join(', ')}.</div>}
              {shownPlots.length > 0 && result.rows.length > 0 && (
                <div className="panel">
                  <div className="xp-bar">
                    <div className="seg" role="group" aria-label="Chart">{CHARTS.filter(([t]) => t !== 'stacked' || (split && shownPlots.every((p) => fields.metrics.get(p.metric)?.additive))).map(([t, label]) => <button key={t} className={chart === t ? 'on' : ''} aria-pressed={chart === t} onClick={() => go({ ...spec, chart: { ...spec.chart, type: t } }, { replace: true })}>{label}</button>)}</div>
                    {mayJoin && <label className="cb-check"><input type="checkbox" checked={together} onChange={(e) => go({ ...spec, chart: { ...spec.chart, together: e.target.checked } }, { replace: true })} /> <span>On one axis</span></label>}
                  </div>
                  <ExplorePicture pic={pic} fields={fields} />
                </div>
              )}
              <div className="panel xp-data">
                <div className="xp-bar">
                  <div className="seg" role="group" aria-label="Show">{(['table', 'sql', 'api'] as const).map((v) => <button key={v} className={view === v ? 'on' : ''} aria-pressed={view === v} onClick={() => setView(v)}>{{ table: 'Table', sql: 'SQL', api: 'Use elsewhere' }[v]}</button>)}</div>
                  <span className="sub xp-count">{result.rows.length.toLocaleString()} {result.rows.length === 1 ? 'row' : 'rows'} · {fmtSecs(result.elapsed)}</span>
                  <button className="sm" onClick={download}>Download CSV</button>
                </div>
                {view === 'table' && (
                  <>
                    {!result.spec.rows.length && !result.spec.columns.length ? (
                      <ExploreNumbers result={result} fields={fields} />
                    ) : result.rows.length ? <div className="table-wrap"><ExploreTable result={result} fields={fields} onSort={sortBy} onPick={pick} /></div> : <Empty>Nothing matches these filters.</Empty>}
                    <div className="xp-foot">
                      <label>Rows <select aria-label="Rows to show" value={spec.limit} onChange={(e) => go({ ...spec, limit: Number(e.target.value) })}>{[...new Set([...LIMITS, spec.limit])].sort((a, b) => a - b).map((l) => <option key={l} value={l}>{l.toLocaleString()}</option>)}</select></label>
                      <label className="cb-check"><input type="checkbox" checked={spec.totals} onChange={(e) => go({ ...spec, totals: e.target.checked })} /> <span>Totals</span></label>
                      <label className="cb-check"><input type="checkbox" checked={auto} onChange={(e) => { setAuto(e.target.checked); localStorage.setItem(autoKey, e.target.checked ? 'on' : 'off') }} /> <span>Update while I change things</span></label>
                    </div>
                    {result.truncated && <p className="hint">There are more than {result.spec.limit.toLocaleString()} rows. Raise the number of rows, or filter.</p>}
                    {result.cells_truncated && <p className="hint">Too many columns to fetch them all: some cells are missing. Filter, or move a field to the rows.</p>}
                    {result.totals_off && result.spec.rows.length > 0 && <p className="hint">Totals are off while a metric is filtered: they would count the rows the filter hides.</p>}
                    {result.periods.map((p, i) => p && ['last', 'this'].includes(result.spec.filters[i].op) && <p key={i} className="hint">{sayFilter(result.spec.filters[i], fields)} is {sayDay(p[0])} to {sayDay(p[1])}.</p>)}
                  </>
                )}
                {view === 'sql' && <><p className="sub" style={{ marginTop: 0 }}>MetricFlow wrote this from your semantic models.</p><pre className="code">{result.sql}</pre></>}
                {view === 'api' && <ApiPanel base={base} spec={result.spec} periods={result.periods} />}
              </div>
            </div>
          )}
        </div>
      </div>
      {ghost}

      {dialog === 'open' && cat && (
        <Overlay title="Saved explorations" onClose={() => setDialog(null)}>
          <ErrorBox error={saveError} />
          <ul className="xp-saved">
            {cat.explorations.map((e) => <li key={e.id}><button className="link" disabled={!e.spec} title={e.problem} onClick={() => e.spec && openSaved(e.spec, e.id)}>{e.name}</button><span className="hint">{e.problem ?? e.created_by}</span>{maySave && mine(e) && <button className="ghost sm" aria-label={`Delete ${e.name}`} onClick={() => remove(e)}><Icon name="x" size={12} /></button>}</li>)}
            {cat.saved_queries.map((s) => <li key={s.name}><button className="link" disabled={!s.spec} title={s.description} onClick={() => s.spec && openSaved(s.spec, null)}>{s.label}</button><span className="hint">{s.problem ?? 'from dbt'}</span></li>)}
          </ul>
        </Overlay>
      )}
      {dialog === 'save' && (
        <Overlay title="Save this exploration" onClose={() => setDialog(null)}>
          <ErrorBox error={saveError} />
          <form onSubmit={(e) => { e.preventDefault(); void save(!!saved && mine(saved)) }}>
            <div className="field"><label htmlFor="xp-name">Name</label><input id="xp-name" autoFocus maxLength={80} value={name} onChange={(e) => setName(e.target.value)} /></div>
            <p className="hint">Everyone in this project can open it. It keeps the question, so it always shows current numbers.</p>
            <div className="row">
              <button type="submit" className="primary" disabled={saving || !name.trim()}>{saved && mine(saved) ? 'Save changes' : 'Save'}</button>
              {saved && mine(saved) && <button type="button" disabled={saving || !name.trim()} onClick={() => void save(false)}>Save as new</button>}
            </div>
          </form>
        </Overlay>
      )}
      {dialog === 'report' && <ToReport base={base} projectId={projectId} spec={{ ...spec, chart: { ...spec.chart, together } }} chart={chart === 'none' ? 'table' : chart} name={title} onClose={() => setDialog(null)} />}
    </>
  )
}
