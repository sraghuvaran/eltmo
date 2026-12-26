import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { api } from '../../api'
import { ErrorBox, useApi } from '../common'
import { MenuButton } from '../ui'
import BlockForm, { type Ctx, type Follow } from './BlockForm'
import { GALLERY, LAYOUT, START, at, blockLabel, finish, followsAs, followsFilter, missing, partHolders, sameSource, sourceOf, strings, tagName, walk, type Block, type Catalog, type Fields, type Outline, type Path } from './model'

const EXPLORED = ['line_chart', 'bar_chart', 'area_chart', 'horizontal_bar_chart', 'table', 'big_value']
interface Draft { block: Block; path: Path | null; parent: Path; follow: Follow | null }

/** Put a report together: what is on the page, a form for each block, and a preview from real data. Every change is a
 *  change to the report's file; the file stays the only copy. */
export default function ReportBuilder({ projectId, report, title, view, address, onChanged, onClose }: {
  projectId: string; report: string; title: string; view: string; address: string; onChanged: () => void; onClose: () => void
}) {
  const root = `/api/projects/${projectId}/reports`
  const { data: fields, error: fieldsError } = useApi<Fields>(`${root}/fields`)
  const { data: catalog, error: catalogError } = useApi<Catalog>(`${root}/catalog`)
  const { data: page, error: pageError, setData: setPage, reload } = useApi<Outline>(`${root}/blocks?report=${encodeURIComponent(report)}`)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [adding, setAdding] = useState<Path | null>(null) // the gallery is open, for this place
  const [search, setSearch] = useState('')
  const navigate = useNavigate()
  const back = (useLocation().state as { undo?: string } | null)?.undo // the page before a chart came back from Explore
  const [undo, setUndo] = useState<string[]>(back === undefined ? [] : [back])
  // used once: after a reload it would undo more than the chart
  useEffect(() => { if (window.history.state?.usr?.undo !== undefined) window.history.replaceState({ ...window.history.state, usr: null }, '') }, [])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [drag, setDrag] = useState<{ path: Path; over?: string } | null>(null)

  const blocks = useMemo(() => page?.blocks ?? [], [page])
  const ctx: Ctx | null = useMemo(() => catalog && fields ? {
    catalog, fields, root, blocks,
    queries: [...walk(blocks)].filter(([, b]) => b.kind === 'sql').map(([, b]) => b.name!),
    filters: [...walk(blocks)].filter(([, b]) => b.kind === 'tag' && (catalog.tags[b.tag!]?.input || b.tag === 'repeat') && strings(b.attrs?.id)[0]).map(([, b]) => ({ id: String(b.attrs!.id), label: String(b.attrs!.title || b.attrs!.label || b.attrs!.id) })),
  } : null, [catalog, fields, root, blocks])

  const ready = useMemo(() => (draft && catalog ? finish(catalog, draft.block, fields) : null), [draft, catalog, fields])
  const todo = ready && catalog ? missing(catalog, ready) ?? (draft?.follow?.paths.length && draft.follow.as === 'where' && !draft.follow.where ? 'Pick what it looks for in the charts.' : null) : null
  const isLayout = !!ready?.tag && LAYOUT.includes(ready.tag)

  // One block is previewed on a page of its own that is never saved; without one, the report itself shows
  const frame = useRef<HTMLIFrameElement>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const wanted = !ready ? 'page' : isLayout || ready.kind === 'sql' ? 'page' : todo ? '' : JSON.stringify(ready)
  const shown = useRef('')
  const version = page?.rev
  useEffect(() => {
    setPreviewError(null)
    if (!wanted) return
    const key = wanted === 'page' ? `${address}#${version}` : wanted
    let live = true
    const timer = setTimeout(async () => {
      if (wanted === 'page') { if (version && shown.current !== key) { shown.current = key; frame.current?.contentWindow?.location.replace(encodeURI(address)) } return }
      try {
        const { path } = await api.post<{ path: string }>(`${root}/preview`, { block: JSON.parse(wanted), report })
        if (!live) return
        shown.current = key
        frame.current?.contentWindow?.location.replace(view + path)
      } catch (e) { if (live) setPreviewError((e as Error).message) }
    }, wanted === 'page' ? 0 : 400)
    return () => { live = false; clearTimeout(timer) }
  }, [wanted, root, view, report, address, version])

  const change = useCallback(async (op: Record<string, unknown>) => {
    if (!page) return false
    setBusy(true); setError(null)
    try {
      const next = await api.post<Outline>(`${root}/blocks`, { report, rev: page.rev, op })
      if (op.action !== 'restore' && next.rev !== page.rev) setUndo((u) => [...u.slice(-19), page.text])
      setPage(next)
      onChanged()
      return true
    } catch (e) { setError((e as Error).message); if (/meantime/.test((e as Error).message)) reload(); return false } finally { setBusy(false) }
  }, [page, report, root, onChanged, setPage, reload])

  // Charts of dbt metrics are put together on the Explore page, which brings them back here
  const explore = (more: Record<string, string>) => navigate(`/p/${projectId}/metrics?${new URLSearchParams({ report, ...more })}`)
  const canExplore = !!fields?.metrics.length
  const addChart = (into: Path) => explore(into.length ? { into: into.join('.') } : {})
  const edit = async (b: Block, path: Path) => {
    if (canExplore && b.kind === 'tag' && b.attrs && EXPLORED.includes(b.tag!) && sourceOf(b.attrs, b.parts)?.from === 'metric') {
      setBusy(true)
      try {
        const got = await api.get<{ spec: unknown; title: string; mark: string }>(`${root}/explore?${new URLSearchParams({ report, path: path.join('.') })}`)
        if (got.spec) { explore({ path: path.join('.'), mark: got.mark, title: got.title, q: JSON.stringify(got.spec) }); return }
      } catch (e) { setError((e as Error).message); return } finally { setBusy(false) }
    }
    open(b, path)
  }

  const open = (block: Block, path: Path | null, parent: Path = []) => {
    if (!catalog) return
    setAdding(null); setError(null)
    let b = structuredClone(block)
    let follow: Follow | null = null
    if (b.kind === 'tag' && b.attrs === null) b = { kind: 'raw', text: b.text }
    else if (b.kind === 'tag' && catalog.tags[b.tag!]?.input) {
      const id = String(b.attrs?.id ?? ''), as = followsAs(b.tag!)
      const mine = path ? [...walk(blocks)].filter(([, x]) => x.kind === 'tag' && followsFilter(x, id)) : []
      const where = as === 'where' ? mine.map(([, x]) => new RegExp(`\\w+ ilike '%\\{\\{${id}\\}\\}%'|\\(\\{\\{${id}\\}\\} = false or .*?\\)(?= and |$)`, 's').exec(String(x.attrs?.where ?? ''))?.[0]).find(Boolean) : undefined
      follow = { as, paths: mine.map(([p]) => p), ...(where ? { where } : {}) }
      if (!path) {
        const base = String(b.attrs?.id ?? 'filter')
        let n = 1; while (ctx?.filters.some((f) => f.id === `${base}${n === 1 ? '' : n}`)) n++
        b.attrs = { ...b.attrs, id: `${base}${n === 1 ? '' : n}` }
      }
    }
    if (!path && b.tag && catalog.tags[b.tag]?.example) b.body = START[b.tag] ?? /%\}\n([\s\S]*?)\n\{% \/\w+ %\}\s*$/.exec(catalog.tags[b.tag].example!)?.[1] ?? ''
    if (!path && b.tag && partHolders(catalog, b.tag).includes('dimension')) b.parts = []
    setDraft({ block: b, path, parent, follow })
  }

  // A new filter starts with every chart on the same data, until the person chooses otherwise
  const setBlock = (block: Block) => setDraft((d) => {
    if (!d) return d
    let follow = d.follow
    if (follow && !d.path && catalog && ctx) {
      const before = sourceOf(d.block.attrs), now = sourceOf(block.attrs)
      const column = String(block.attrs?.value_column ?? '')
      if (follow.as === 'filters' && column && (column !== d.block.attrs?.value_column || !sameSource(before, now))) {
        const fits = [...walk(blocks)].filter(([, b]) => b.kind === 'tag' && b.attrs && !catalog.tags[b.tag!]?.input && catalog.tags[b.tag!]?.attributes.some((a) => a.name === 'filters') && (now ? sameSource(sourceOf(b.attrs, b.parts), now) : !!sourceOf(b.attrs, b.parts)))
          .filter(([, b]) => now?.from !== 'metric' || column === 'metric_time' || strings(b.attrs!.metric).concat((b.parts ?? []).flatMap((p) => strings(p.attrs.metric))).every((m) => ctx.fields.metrics.find((x) => x.name === m)?.dimensions.includes(column) ?? true))
        follow = { ...follow, paths: fits.map(([p]) => p) }
      }
    }
    const was = String(d.block.attrs?.id ?? ''), id = String(block.attrs?.id ?? '')
    if (follow?.where && was !== id) follow = { ...follow, where: follow.where.replaceAll(`{{${was}}}`, `{{${id}}}`) }
    return { ...d, block, follow }
  })

  const save = async () => {
    if (!draft || !ready) return
    const follow = draft.follow && (draft.follow.paths.length || draft.path) && !(draft.follow.as === 'where' && !draft.follow.where) ? { follow: draft.follow } : {}
    const op = draft.path ? { action: 'replace', path: draft.path, block: ready, ...follow }
      : { action: 'add', parent: draft.parent, block: ready, ...follow, ...(catalog?.tags[ready.tag ?? '']?.input && !draft.parent.length ? { place: 'top' } : {}) }
    if (await change(op)) setDraft(null)
  }

  const holders = useMemo(() => [...walk(blocks)].filter(([, b]) => b.children), [blocks])
  const moveUnder = (path: Path, b: Block) => holders.filter(([p, h]) => String(p) !== String(path.slice(0, -1)) && !String([...p, '']).startsWith(String([...path, ''])) && !['tabs', 'accordion'].includes(h.tag!) && (h.tag !== 'filter_bar' || catalog?.tags.filter_bar.children?.includes(b.tag ?? '')))
  const drop = (to: Path, into: boolean) => {
    if (!drag) return
    const path = drag.path
    setDrag(null)
    change(into ? { action: 'move', path, parent: to } : { action: 'move', path, parent: to.slice(0, -1), at: to[to.length - 1] })
  }

  const list = (some: Block[], above: Path) => (
    <ul className="cb-blocks" aria-label={above.length ? undefined : 'On this page'}>
      {some.map((b, i) => {
        const path = [...above, i], key = path.join('.'), { type, name } = blockLabel(b), what = `${type} ${name}`.trim()
        const fixed = b.tag === 'tab' || b.tag === 'accordion_item'
        return (
          <li key={key}>
            <div className={'cb-row' + (drag?.over === key ? ' over' : '') + (drag?.over === `${key}>` ? ' into' : '')} draggable={!busy}
              onDragStart={(e) => { e.stopPropagation(); e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', key); setDrag({ path }) }} onDragEnd={() => setDrag(null)}
              onDragOver={(e) => { if (!drag || String([...path, '']).startsWith(String([...drag.path, '']))) return; e.preventDefault(); const box = e.currentTarget.getBoundingClientRect(); const over = b.children && !['tabs', 'accordion'].includes(b.tag!) && e.clientY > box.top + box.height / 2 ? `${key}>` : key; if (drag.over !== over) setDrag({ ...drag, over }) }}
              onDrop={(e) => { e.preventDefault(); drop(path, !!drag?.over?.endsWith('>')) }}>
              <button className="name" title={`Change ${what}`} disabled={busy} onClick={() => void edit(b, path)}><span className="sub">{type}</span> {name}</button>
              {b.children && <button className="icon" disabled={busy} title={b.tag === 'tabs' ? 'Add a tab' : b.tag === 'accordion' ? 'Add a section' : 'Add inside'} aria-label={`Add inside ${what}`}
                onClick={() => (b.tag === 'tabs' || b.tag === 'accordion' ? open({ kind: 'tag', tag: b.tag === 'tabs' ? 'tab' : 'accordion_item', attrs: {} }, null, path) : (setAdding(path), setSearch('')))}>+</button>}
              <button className="icon" disabled={busy || i === 0} title="Move up" aria-label={`Move ${what} up`} onClick={() => change({ action: 'move', path, parent: above, at: i - 1 })}>↑</button>
              <button className="icon" disabled={busy || i === some.length - 1} title="Move down" aria-label={`Move ${what} down`} onClick={() => change({ action: 'move', path, parent: above, at: i + 2 })}>↓</button>
              <MenuButton only label={`More for ${what}`} icon="more" variant="ghost" items={[
                { label: 'Change', onClick: () => void edit(b, path) },
                ...(b.kind === 'tag' && EXPLORED.includes(b.tag!) && sourceOf(b.attrs, b.parts)?.from === 'metric' ? [{ label: 'All settings', onClick: () => open(b, path) }] : []),
                ...(b.kind === 'tag' && !b.children ? [{ label: 'Edit as text', onClick: () => setDraft({ block: { kind: 'raw', text: b.text }, path, parent: above, follow: null }) }] : []),
                ...(b.text && !b.children && !b.attrs?.id ? [{ label: 'Duplicate', onClick: () => void change({ action: 'add', parent: above, at: i + 1, block: { kind: 'raw', text: b.text } }) }] : []),
                ...(i > 0 && !fixed && b.kind !== 'sql' && some[i - 1].kind !== 'sql' && !above.some((_, n) => at(blocks, above.slice(0, n + 1))?.tag === 'row') ? [{ label: 'Put beside the one above', onClick: () => change({ action: 'beside', path }) }] : []),
                ...(fixed ? [] : moveUnder(path, b).map(([p, h]) => { const l = blockLabel(h); return { label: `Move into ${l.type} ${l.name || p.map((x) => x + 1).join('.')}`.trim(), onClick: () => void change({ action: 'move', path, parent: p }) } })),
                ...(above.length && !fixed ? [{ label: 'Move out', onClick: () => void change({ action: 'move', path, parent: above.slice(0, -1), at: above[above.length - 1] + 1 }) }] : []),
                ...(b.children?.length && !fixed && !['tabs', 'accordion'].includes(b.tag!) ? [{ label: 'Remove, keep what is inside', onClick: () => void change({ action: 'remove', path, keep: true }) }] : []),
                { label: 'Remove', onClick: () => void change({ action: 'remove', path }) },
              ]} />
            </div>
            {b.children && (b.children.length ? list(b.children, path) : <div className="cb-hollow"><button className="link" disabled={busy} onClick={() => { setAdding(path); setSearch('') }}>Add something</button></div>)}
          </li>
        )
      })}
    </ul>
  )

  const settings = page?.settings ?? {}
  const setting = (name: string, value: unknown) => change({ action: 'settings', settings: { [name]: value } })
  const holder = adding?.length ? at(blocks, adding) : undefined
  const wantedText = search.trim().toLowerCase()
  const problem = fieldsError || catalogError || pageError || error

  return (
    <div className="chart-builder">
      <div className="cb-form">
        <div className="spread cb-top">
          <b>{draft ? (draft.path ? 'Change' : 'Add') : adding ? 'Add to' : 'Edit'} {draft ? (draft.block.kind === 'text' ? 'text' : draft.block.kind === 'raw' ? 'as text' : draft.block.kind === 'sql' ? 'a query' : tagName(draft.block.tag!).toLowerCase()) : holder ? tagName(holder.tag!).toLowerCase() : title}</b>
          <div className="row">
            {!draft && !adding && undo.length > 0 && <button disabled={busy} onClick={async () => { if (await change({ action: 'restore', text: undo[undo.length - 1] })) setUndo((u) => u.slice(0, -1)) }}>Undo</button>}
            {draft || adding ? <button onClick={() => { setDraft(null); setAdding(null); setError(null) }}>Back</button> : <button onClick={onClose}>Done</button>}
          </div>
        </div>
        <ErrorBox error={problem} />
        {fields?.problem && <div className="notice">{fields.problem}</div>}
        {!draft && !adding && page && (
          <>
            <div className="row cb-add">
              <button className="primary" disabled={busy || !ctx} onClick={() => { if (canExplore) addChart([]); else { setAdding([]); setSearch('') } }}>Add chart</button>
              <button disabled={busy || !ctx} onClick={() => { setAdding([]); setSearch('') }}>Add something else</button>
            </div>
            {blocks.length ? list(blocks, []) : <p className="sub">Nothing here yet.</p>}
            <p className="sub cb-tip">Click a line to change it; its menu has <b>All settings</b> of a chart. Drag it, or use its menu, to move it, put it beside another or take it out.</p>
            <label className="cb-check"><input type="checkbox" disabled={busy} checked={settings.cross_filter === true} onChange={(e) => setting('cross_filter', e.target.checked ? true : null)} /> <span>Clicking a chart filters the others</span></label>
            <details className="cb-more"><summary>Report settings</summary>
              <div className="cb-set"><div className="cb-name">Title</div><div className="cb-value"><input key={`t${page.rev}`} aria-label="Report title" defaultValue={String(settings.title ?? '')} placeholder={title} onBlur={(e) => e.target.value.trim() && e.target.value !== settings.title && setting('title', e.target.value.trim())} /></div></div>
              <div className="cb-set"><div className="cb-name">Description</div><div className="cb-value"><input key={`d${page.rev}`} aria-label="Report description" defaultValue={String(settings.description ?? '')} onBlur={(e) => e.target.value !== (settings.description ?? '') && setting('description', e.target.value.trim() || null)} /></div></div>
              <div className="cb-set"><div className="cb-name">Width</div><div className="cb-value"><select aria-label="Report width" value={String(settings.page_width ?? '')} onChange={(e) => setting('page_width', e.target.value || null)}><option value="">Default</option><option value="article">Narrow column</option><option value="full">Full width</option></select></div></div>
              <div className="cb-set"><div className="cb-name">Refresh every</div><div className="cb-value"><select aria-label="Refresh every" value={String(settings.auto_refresh ?? '')} onChange={(e) => setting('auto_refresh', e.target.value ? +e.target.value : null)}><option value="">Never</option>{[60, 300, 900, 3600].map((s) => <option key={s} value={s}>{s < 3600 ? `${s / 60} min` : '1 hour'}</option>)}{!!settings.auto_refresh && ![60, 300, 900, 3600].includes(settings.auto_refresh as number) && <option value={String(settings.auto_refresh)}>{String(settings.auto_refresh)} seconds</option>}</select></div></div>
              {([['cards', 'Put each block on a card'], ['table_of_contents', 'Show a table of contents'], ['down_is_good', 'A fall is good news']] as const).map(([k, l]) => <label key={k} className="cb-check"><input type="checkbox" disabled={busy} checked={settings[k] === true} onChange={(e) => setting(k, e.target.checked ? true : null)} /> <span>{l}</span></label>)}
            </details>
          </>
        )}
        {!draft && adding && ctx && (
          <>
            <input autoFocus aria-label="Search what to add" placeholder="Search: chart, filter, tabs, map…" value={search} onChange={(e) => setSearch(e.target.value)} style={{ width: '100%', marginBottom: 12 }} />
            {canExplore && holder?.tag !== 'filter_bar' && !wantedText && <div className="field"><button className="primary" onClick={() => addChart(adding)}>Chart from your metrics</button><p className="hint">Drag metrics and fields together. The charts below also work on a table or a query.</p></div>}
            {GALLERY.map(([group, all]) => {
              const some = all.filter((e) => {
                const t = ctx.catalog.tags[e.block.tag ?? '']
                if (holder?.tag === 'filter_bar' && !ctx.catalog.tags.filter_bar.children?.includes(e.block.tag ?? '')) return false
                return !wantedText || [group, e.label, e.block.tag, t?.help, ...(t?.keywords ?? [])].join(' ').toLowerCase().includes(wantedText)
              })
              return some.length ? <div className="field" key={group}><label>{group}</label><div className="cb-gallery">{some.map((e) => <button key={e.label} title={ctx.catalog.tags[e.block.tag ?? '']?.help} onClick={() => open(e.block, null, adding)}>{e.label}</button>)}</div></div> : null
            })}
          </>
        )}
        {draft && ctx && (
          <>
            <BlockForm key={String(draft.path)} ctx={ctx} block={draft.block} onChange={setBlock} follow={draft.follow} onFollow={(follow) => setDraft((d) => d && { ...d, follow })} path={draft.path} />
            <div className="cb-save">
              {todo && <div className="sub">{todo}</div>}
              <button className="primary" disabled={busy || !!todo || !!previewError} onClick={save}>{busy ? 'Saving…' : draft.path ? 'Save' : 'Add to report'}</button>
              <button onClick={() => setDraft(null)}>Cancel</button>
            </div>
          </>
        )}
      </div>
      <div className="cb-preview" aria-label="Preview">
        {!wanted ? <div className="cb-empty sub">{todo}</div> : previewError && <div style={{ padding: 12 }}><ErrorBox error={previewError} /></div>}
        <iframe ref={frame} title="Preview" className="report-frame" style={{ display: !wanted || previewError ? 'none' : undefined }} />
      </div>
    </div>
  )
}
