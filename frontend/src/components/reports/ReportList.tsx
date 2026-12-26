import { useState } from 'react'
import { api } from '../../api'
import { ifConfirmed } from '../confirm'
import { ErrorBox } from '../common'
import Icon from '../Icon'
import { MenuButton } from '../ui'
import type { Folder, Target } from './ReportAccess'

export interface ListPage { slug: string; path: string; title: string; description: string | null; file: string; missing: string[]; missing_metrics: string[]; blocked: string[] }
type Dragged = { kind: 'page' | 'folder'; path: string }
const parentOf = (path: string) => path.split('/').slice(0, -1).join('/')

/** The reports in their folders: search, favourites, and for people who may edit, everything to keep them in order. */
export default function ReportList({ projectId, pages, folders, stars, current, canEdit, canShare, onOpen, onShare, onEditFile, onNew, onChanged }: {
  projectId: string; pages: ListPage[]; folders: Folder[]; stars: string[]; current: string; canEdit: boolean; canShare: boolean
  onOpen: (path: string) => void; onShare: (t: Target) => void; onEditFile: (file: string) => void; onNew: (folder: string) => void
  onChanged: (moved?: string) => Promise<unknown>
}) {
  const root = `/api/projects/${projectId}/reports`
  const key = `eltmo-report-folders-${projectId}`
  const [closed, setClosed] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem(key) ?? '[]') } catch { return [] } })
  const [search, setSearch] = useState('')
  const [naming, setNaming] = useState<{ op: Record<string, unknown>; label: string; value: string } | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [drag, setDrag] = useState<Dragged | null>(null)
  const [over, setOver] = useState<string | null>(null)

  const act = async (op: Record<string, unknown>) => {
    setBusy(true); setError(null)
    try {
      const done = await api.post<{ report?: string; folder?: string }>(`${root}/organize`, op)
      // The open report may have moved, by itself or with its folder
      const from = op.action === 'move' ? String(op.report ?? op.folder) : ''
      const to = done.report ?? done.folder ?? ''
      await onChanged(from && (current === from || current.startsWith(`${from}/`)) ? to + current.slice(from.length) : undefined)
      return true
    } catch (e) { setError((e as Error).message); return false } finally { setBusy(false) }
  }
  const star = async (slug: string, on: boolean) => { setError(null); try { await api.put(`${root}/stars`, { report: slug, on }); await onChanged() } catch (e) { setError((e as Error).message) } }
  const toggle = (path: string) => setClosed((c) => { const n = c.includes(path) ? c.filter((x) => x !== path) : [...c, path]; localStorage.setItem(key, JSON.stringify(n)); return n })
  const under = (f: string, parent: string) => parentOf(f) === parent
  const folderName = (path: string): string => path ? [...(parentOf(path) ? [folderName(parentOf(path))] : []), folders.find((f) => f.path === path)?.title ?? path].join(' / ') : 'the top'

  const drop = (to: string) => {
    if (drag && parentOf(drag.path) !== to && !(drag.kind === 'folder' && `${to}/`.startsWith(`${drag.path}/`))) void act({ action: 'move', [drag.kind === 'page' ? 'report' : 'folder']: drag.path, to })
    setDrag(null); setOver(null)
  }
  const target = (to: string) => drag ? {
    onDragOver: (e: React.DragEvent) => { e.preventDefault(); e.stopPropagation(); if (over !== to) setOver(to) },
    onDrop: (e: React.DragEvent) => { e.preventDefault(); e.stopPropagation(); drop(to) },
  } : {}
  const dragging = (d: Dragged) => canEdit ? { draggable: true, onDragStart: (e: React.DragEvent) => { e.stopPropagation(); e.dataTransfer.setData('text/plain', d.path); e.dataTransfer.effectAllowed = 'move'; setDrag(d) }, onDragEnd: () => { setDrag(null); setOver(null) } } : {}
  const places = (d: Dragged) => ['', ...folders.map((f) => f.path)].filter((f) => f !== parentOf(d.path) && !(d.kind === 'folder' && `${f}/`.startsWith(`${d.path}/`)))
    .map((to) => ({ label: `Move to ${folderName(to)}`, disabled: busy, onClick: () => void act({ action: 'move', [d.kind === 'page' ? 'report' : 'folder']: d.path, to }) }))
  const shift = (all: string[], i: number, by: number, op: (l: string[]) => Record<string, unknown>) => {
    const n = [...all]; const [x] = n.splice(i, 1); n.splice(i + by, 0, x)
    return { disabled: busy || i + by < 0 || i + by >= all.length, onClick: () => void act({ action: 'order', ...op(n) }) }
  }

  const page = (p: ListPage, depth: number, where?: string) => {
    const starred = stars.includes(p.slug), same = pages.filter((x) => under(x.slug, parentOf(p.slug)) && x.path !== '/').map((x) => x.slug), i = same.indexOf(p.slug)
    const order = (n: string[]) => ({ parent: parentOf(p.slug), reports: n })
    return (
      <div key={(where ?? '') + p.slug} role="listitem" className={'tree-row report-row' + (p.slug === current ? ' on' : '')} style={{ paddingLeft: 8 + depth * 16 }} {...(where ? {} : dragging({ kind: 'page', path: p.slug }))} {...(where ? {} : target(parentOf(p.slug)))}>
        <button className="name" title={p.description ?? p.file} aria-current={p.slug === current ? 'page' : undefined} onClick={() => onOpen(p.path)}>{p.title}{where && parentOf(p.slug) && <span className="sub"> in {folderName(parentOf(p.slug))}</span>}</button>
        {(p.missing.length > 0 || p.missing_metrics.length > 0 || p.blocked.length > 0) && <span className="badge b-warn">check</span>}
        <button className={'star' + (starred ? ' on' : '')} aria-pressed={starred} aria-label={`Favourite ${p.title}`} title={starred ? 'Remove from favourites' : 'Add to favourites'} onClick={() => star(p.slug, !starred)}>{starred ? '★' : '☆'}</button>
        {(canEdit || canShare) && !where && <MenuButton only label={`More for ${p.title}`} icon="more" variant="ghost" items={[
          ...(canShare ? [{ label: 'Share', onClick: () => onShare({ kind: 'page', path: p.slug, title: p.title }) }] : []),
          ...(canEdit ? [
            { label: 'Rename', onClick: () => setNaming({ op: { action: 'rename', report: p.slug }, label: 'Name of the report', value: p.title }) },
            { label: 'Edit file', onClick: () => onEditFile(p.file) },
            { label: 'Delete', onClick: () => ifConfirmed(`Delete the report ${p.title}? Its file ${p.file} goes from your branch. Until you commit, you can bring it back on the Git page.`, () => act({ action: 'delete', report: p.slug }), 'Delete') },
            ...(p.path === '/' ? [] : [{ label: 'Move up', ...shift(same, i, -1, order) }, { label: 'Move down', ...shift(same, i, 1, order) }, ...places({ kind: 'page', path: p.slug })]),
          ] : []),
        ]} />}
      </div>
    )
  }
  const level = (parent: string, depth: number): React.ReactNode => (
    <>
      {pages.filter((p) => under(p.slug, parent)).map((p) => page(p, depth))}
      {folders.filter((f) => under(f.path, parent)).map((f) => {
        const open = !closed.includes(f.path), same = folders.filter((x) => under(x.path, parent)).map((x) => x.path), i = same.indexOf(f.path)
        const order = (n: string[]) => ({ parent, folders: n })
        const empty = !pages.some((p) => p.slug.startsWith(`${f.path}/`)) && !folders.some((x) => x.path.startsWith(`${f.path}/`))
        return (
          <div key={f.path} role="listitem" {...target(f.path)}>
            <div className={'tree-row report-row folder' + (over === f.path ? ' drop' : '')} style={{ paddingLeft: 8 + depth * 16 }} {...dragging({ kind: 'folder', path: f.path })}>
              <button className="name" aria-expanded={open} onClick={() => toggle(f.path)}><span className={'chev' + (open ? '' : ' shut')}><Icon name="chevron" size={12} /></span>{f.title}</button>
              {(canEdit || canShare) && <MenuButton only label={`More for ${f.title}`} icon="more" variant="ghost" items={[
                ...(canShare ? [{ label: 'Share', onClick: () => onShare({ kind: 'folder', path: f.path, title: f.title }) }] : []),
                ...(canEdit ? [
                  { label: 'New report here', onClick: () => onNew(f.path) },
                  { label: 'New folder here', onClick: () => setNaming({ op: { action: 'new_folder', parent: f.path }, label: `New folder in ${f.title}`, value: '' }) },
                  { label: 'Rename', onClick: () => setNaming({ op: { action: 'rename', folder: f.path }, label: 'Name of the folder', value: f.title }) },
                  { label: 'Move up', ...shift(same, i, -1, order) }, { label: 'Move down', ...shift(same, i, 1, order) },
                  ...places({ kind: 'folder', path: f.path }),
                  { label: 'Delete', disabled: !empty, onClick: () => ifConfirmed(`Delete the empty folder ${f.title}?`, () => act({ action: 'delete', folder: f.path }), 'Delete') },
                ] : []),
              ]} />}
            </div>
            {open && <div role="list" aria-label={f.title}>{empty && <div className="sub" style={{ paddingLeft: 26 + depth * 16, fontSize: 12.5 }}>Empty</div>}{level(f.path, depth + 1)}</div>}
          </div>
        )
      })}
    </>
  )
  const wanted = search.trim().toLowerCase()
  const found = pages.filter((p) => `${p.title} ${p.description ?? ''} ${folderName(parentOf(p.slug))}`.toLowerCase().includes(wanted))
  const starred = pages.filter((p) => stars.includes(p.slug))
  return (
    <>
      <div className="report-tools">
        <input type="search" aria-label="Search reports" placeholder="Search reports" value={search} onChange={(e) => setSearch(e.target.value)} />
        {canEdit && <button className="icon" title="New folder" aria-label="New folder" onClick={() => setNaming({ op: { action: 'new_folder', parent: '' }, label: 'New folder', value: '' })}><Icon name="folder" size={15} /></button>}
      </div>
      {naming && (
        <form className="report-name" onSubmit={async (e) => { e.preventDefault(); if (await act({ ...naming.op, title: naming.value })) setNaming(null) }}>
          <label htmlFor="report-naming">{naming.label}</label>
          <input id="report-naming" autoFocus value={naming.value} onChange={(e) => setNaming({ ...naming, value: e.target.value })} onKeyDown={(e) => { if (e.key === 'Escape') setNaming(null) }} />
          <div className="row"><button className="primary" disabled={busy || !naming.value.trim()}>Save</button><button type="button" onClick={() => setNaming(null)}>Cancel</button></div>
        </form>
      )}
      {error && <div style={{ padding: '0 8px' }}><ErrorBox error={error} /></div>}
      <div className={'tree-list' + (over === '' ? ' drop' : '')} role="list" aria-label="Reports" {...target('')}>
        {wanted ? (found.length ? found.map((p) => page(p, 0, 'found:')) : <div className="sub" style={{ padding: 8 }}>No report matches.</div>) : (
          <>
            {starred.length > 0 && <div role="list" aria-label="Favourites" className="report-stars"><div className="sub">Favourites</div>{starred.map((p) => page(p, 0, 'star:'))}</div>}
            {level('', 0)}
          </>
        )}
      </div>
    </>
  )
}
