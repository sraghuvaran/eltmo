import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, getEnv } from '../api'
import { useSession } from '../components/auth'
import { ifConfirmed } from '../components/confirm'
import Combobox from '../components/Combobox'
import { Empty, ErrorBox, useApi, Loading } from '../components/common'
import ReportAccess, { AccessOverview, audienceText, type AccessInfo, type Folder, type Target } from '../components/reports/ReportAccess'
import ReportList from '../components/reports/ReportList'
import { MenuButton } from '../components/ui'
import ReportBuilder from '../components/reports/ReportBuilder'
import { Splitter, usePane } from '../components/panes'
import { opts, usePickLists } from '../components/pickLists'

interface Report {
  slug: string; path: string; file: string; title: string; description: string | null
  models: { name: string; unique_id: string }[]; missing: string[]; blocked: string[]
  metrics: { name: string; label: string }[]; missing_metrics: string[]
}
interface Listing { available: boolean; environment: string; view: number; pages: Report[]; folders: Folder[]; stars: string[]; access: AccessInfo | null }

function NewReport({ projectId, folders, folder: start, onDone }: { projectId: string; folders: Folder[]; folder: string; onDone: (created?: { file: string; slug: string }) => void }) {
  const lists = usePickLists(projectId)
  const [title, setTitle] = useState('')
  const [model, setModel] = useState('')
  const [folder, setFolder] = useState(start)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const create = async () => {
    setBusy(true); setError(null)
    try { onDone(await api.post<{ file: string; slug: string }>(`/api/projects/${projectId}/reports`, { title, model, folder })) }
    catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="panel" style={{ marginBottom: 12 }}>
      <ErrorBox error={error} />
      <div className="row" style={{ flexWrap: 'wrap', alignItems: 'flex-end' }}>
        <div className="field" style={{ flex: '1 1 220px' }}>
          <label htmlFor="report-title">Name</label>
          <input id="report-title" autoFocus value={title} placeholder="Sales overview" onChange={(e) => setTitle(e.target.value)} />
        </div>
        {folders.length > 0 && <div className="field" style={{ flex: '1 1 160px' }}>
          <label htmlFor="report-folder">Folder</label>
          <select id="report-folder" value={folder} onChange={(e) => setFolder(e.target.value)}><option value="">None</option>{folders.map((f) => <option key={f.path} value={f.path}>{f.path.split('/').map((_, i, a) => folders.find((x) => x.path === a.slice(0, i + 1).join('/'))?.title).join(' / ')}</option>)}</select>
        </div>}
        <div className="field" style={{ flex: '1 1 220px' }}>
          <label>Model to start from (optional)</label>
          <Combobox ariaLabel="Model to start from" options={opts(lists?.models)} value={model} onChange={setModel} placeholder="None: add charts myself" />
        </div>
      </div>
      <div className="row">
        <button className="primary" disabled={busy || !title.trim()} onClick={create}>{busy ? 'Creating…' : 'Create report'}</button>
        <button onClick={() => onDone()}>Cancel</button>
      </div>
    </div>
  )
}

/** The report at the top of the list: a page of the folder itself comes before those in folders. */
function firstOf(pages: Report[], folders: Folder[], parent = ''): Report | undefined {
  const inside = (path: string) => path.split('/').slice(0, -1).join('/') === parent
  const page = pages.find((p) => inside(p.slug))
  if (page) return page
  for (const f of folders.filter((x) => inside(x.path))) { const found = firstOf(pages, folders, f.path); if (found) return found }
}

export default function Reports() {
  const { projectId = '' } = useParams()
  const envId = getEnv(projectId)
  const { can } = useSession()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const pane = usePane('reports-list', 240, 160, 480)
  const { data, error, reload, setData } = useApi<Listing>(`/api/projects/${projectId}/reports`, [envId])
  const [creating, setCreating] = useState<string | null>(null) // the folder it goes to
  const building = params.has('edit') // in the address, so that coming back from Explore opens it again
  // read from the address itself: the report in the frame and a click can both change it before the page is drawn again
  const edit = (on: boolean) => setParams(() => { const n = new URLSearchParams(window.location.search); if (on) n.set('edit', '1'); else n.delete('edit'); return n }, { replace: true })
  const [sharing, setSharing] = useState<Target | null>(null)
  const [overview, setOverview] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const frame = useRef<HTMLIFrameElement>(null)

  const wanted = params.get('report') ?? ''
  const pages = useMemo(() => data?.pages ?? [], [data])
  // `/sales/` and `/sales` are the same page, and so are a folder and its index
  const find = (path: string) => pages.find((p) => p.path === path || p.path === `${path.replace(/\/$/, '')}/index`)
  const current = find(wanted) ?? firstOf(pages, data?.folders ?? [])
  // An old or shared link can name a report that is gone or not shared with this person: say so, do not just open another
  const [missing, setMissing] = useState<{ wanted: string; instead: string | undefined } | null>(null)
  if (data && wanted && !find(wanted) && missing?.wanted !== wanted) setMissing({ wanted, instead: current?.path })
  const canEdit = can('developer') && data?.view === 0
  const canShare = !!data?.access && !data.access.problem

  // Following a link inside a report changes the page in the frame: keep the list and the address in step
  const base = data ? `/api/projects/${projectId}/reports/view/${data.view}` : ''
  const shown = useRef('')
  const [opened, setOpened] = useState('') // the frame that has drawn something
  useEffect(() => {
    const onMessage = (e: MessageEvent) => {
      if (e.origin !== location.origin || e.source !== frame.current?.contentWindow || e.data?.type !== 'eltmo-report') return
      const path = String(e.data.path)
      shown.current = base + path
      setOpened(base)
      const now = new URLSearchParams(window.location.search)
      if (now.get('report') === path) return
      now.set('report', path)
      setParams(now, { replace: true })
    }
    window.addEventListener('message', onMessage)
    return () => window.removeEventListener('message', onMessage)
  }, [setParams, base])

  // The frame starts at the first report. After that it is moved by hand: its src attribute does not follow when a
  // link inside the report moves it
  const target = current?.path ?? ''
  useEffect(() => { if (base) localStorage.setItem(`eltmo.reports.${projectId}`, String(Date.now())) }, [base, projectId])
  const address = base && target ? base + target : ''
  const start = useRef({ base: '', address: '' })
  if (address && start.current.base !== base) start.current = { base, address }
  useEffect(() => {
    if (address && address === start.current.address && !shown.current.startsWith(`${base}/`)) shown.current = address
    if (!address || address === shown.current) return
    shown.current = address
    frame.current?.contentWindow?.location.replace(encodeURI(address))
  }, [address, base])

  const isBuilding = building && canEdit && !!current
  const editFile = (file: string) => navigate(`/p/${projectId}/develop?file=${encodeURIComponent(file)}`)
  const remove = (r: Report) => ifConfirmed(`Delete the report ${r.title}? Its file ${r.file} goes from your branch. Until you commit, you can bring it back on the Git page.`, async () => {
    try {
      await api.post(`/api/projects/${projectId}/reports/organize`, { action: 'delete', report: r.slug })
      setSharing(null); setOverview(false); setProblem(null)
      await reload(); setParams({})
    } catch (e) { setProblem((e as Error).message) }
  }, 'Delete')
  const reopen = () => { frame.current?.contentWindow?.location.replace(encodeURI(address)) }
  // Charts are kept for a few minutes: this asks the warehouse again
  const refresh = async () => {
    try { setData(await api.get<Listing>(`/api/projects/${projectId}/reports?fresh=true`)) } catch { reload() }
    reopen()
  }

  return (
    <div className="ide">
      <div className="ide-head">
        <div>
          <h1>Reports</h1>
          <div className="sub">Charts and tables on your models{data ? <>, showing <b>{data.environment}</b> data</> : ''}. Reports are files in <code>reports/pages</code> of your repository.</div>
        </div>
        <div className="row">
          {!!pages.length && !canShare && !canEdit && <button onClick={refresh} title="Load the report again with fresh data">Refresh</button>}
          {!!pages.length && (canShare || canEdit) && <MenuButton label="More" items={[
            { label: 'Refresh the data', onClick: refresh },
            ...(canShare ? [{ label: 'Who sees what', onClick: () => { edit(false); setOverview(true) } }] : []),
            ...(canEdit && current ? [{ label: 'Edit file', onClick: () => editFile(current.file) }, { label: 'Delete report', onClick: () => remove(current) }] : []),
          ]} />}
          {canShare && current && !isBuilding && <button onClick={() => setSharing({ kind: 'page', path: current.slug, title: current.title })}>Share</button>}
          {canEdit && data?.available && current && !isBuilding && <button onClick={() => { setOverview(false); edit(true) }}>Edit report</button>}
          {canEdit && data?.available && <button className="primary" onClick={() => setCreating('')}>New report</button>}
        </div>
      </div>
      <ErrorBox error={error ?? problem} />
      {missing && missing.instead === current?.path && <div className="notice" role="status">There is no report at <span className="mono">{missing.wanted}</span>, or it is not shared with you.{current && <> This is {current.title} instead.</>}</div>}
      {!data && !error && <Loading />}
      {creating !== null && <NewReport key={creating} projectId={projectId} folders={data?.folders ?? []} folder={creating} onDone={async (made) => {
        setCreating(null)
        // The list first: until it has the new report, the page would open the builder on another one
        if (made) { setOverview(false); await reload(); setParams({ report: `/${made.slug}`, edit: '1' }) }
      }} />}
      {sharing && data?.access && <ReportAccess key={sharing.kind + sharing.path} projectId={projectId} target={sharing} access={data.access} environment={data.environment} development={data.view === 0}
        onDone={(saved) => { setSharing(null); if (saved) reload() }} />}
      {data?.access?.problem && <div className="notice">{data.access.problem}</div>}
      {!!data?.access?.warnings.length && <div className="notice">Check <code>reports/access.yaml</code>: {data.access.warnings.join(' ')}</div>}
      {data && !data.available && <div className="notice">Reports are turned off or the Evidence program is not installed on this server. An admin can find the steps in the Reports documentation (Help).</div>}
      {data?.available && !pages.length && creating === null && (
        <Empty>
          <p>No reports in {data.environment} yet.</p>
          <p className="sub">{canEdit ? 'Create one and add charts from your metrics and models.' : can('developer') ? 'Create one in Development, then send it here from Deploy.' : 'Reports your team publishes will show up here.'}</p>
        </Empty>
      )}
      {data?.available && current && (
        <div className="ide-body report-body" style={{ gridTemplateColumns: pane.collapsed ? '0 9px minmax(0, 1fr)' : `${pane.size}px 9px minmax(0, 1fr)` }}>
          <div className="ide-tree">
            <ReportList projectId={projectId} pages={pages} folders={data.folders} stars={data.stars} current={current.slug} canEdit={canEdit} canShare={canShare}
              onOpen={(path) => { setSharing(null); setOverview(false); setParams({ report: path }) }} onShare={setSharing} onEditFile={editFile} onNew={setCreating}
              onChanged={async (moved) => { await reload(); if (moved) setParams({ report: `/${moved}` }) }} />
          </div>
          <Splitter dir="col" size={pane.size} min={pane.min} max={pane.max} collapsed={pane.collapsed}
            onChange={pane.setSize} onToggle={pane.toggle} onReset={pane.reset} label="Resize the report list" />
          <div className="ide-main">
            {overview && data.access && <AccessOverview projectId={projectId} pages={pages} folders={data.folders} access={data.access} environment={data.environment} onShare={setSharing} onClose={() => setOverview(false)} />}
            {!overview && current.missing.length > 0 && <div className="notice" style={{ margin: 8 }}>This report reads {current.missing.join(', ')}, which {current.missing.length > 1 ? 'are' : 'is'} not in {data.environment}. Build {current.missing.length > 1 ? 'them' : 'it'} there, or fix the name in the report.</div>}
            {!overview && current.missing_metrics.length > 0 && <div className="notice" style={{ margin: 8 }}>This report uses the metric{current.missing_metrics.length > 1 ? 's' : ''} {current.missing_metrics.join(', ')}, which dbt does not define in {data.environment}. Build the project there, or fix the name in the report.</div>}
            {!overview && current.blocked.length > 0 && <div className="notice" style={{ margin: 8 }}>This report uses {current.blocked.join(', ')}, which this server does not allow because {current.blocked.length > 1 ? 'they run' : 'it runs'} custom code or load{current.blocked.length > 1 ? '' : 's'} from other sites. That part will not show. An admin can allow it with the setting ELTMO_REPORTS_OUTSIDE.</div>}
            {isBuilding && <ReportBuilder key={current.slug} projectId={projectId} report={current.slug} title={current.title} view={base} address={address} onChanged={reload} onClose={() => { edit(false); reopen() }} />}
            {!isBuilding && !overview && opened !== base && <div className="sub report-opening" role="status">Opening the report…</div>}
            <iframe key={base} ref={frame} src={encodeURI(start.current.address)} title={current.title} className="report-frame" style={isBuilding || overview ? { display: 'none' } : undefined} onLoad={() => setOpened(base)} />
            {!isBuilding && !overview && !!data.access?.audience[current.slug] && <div className="sub report-models">Seen by {audienceText(data.access.audience[current.slug])}</div>}
            {!isBuilding && !overview && current.models.length + current.metrics.length > 0 && (
              <div className="sub report-models">Reads {current.metrics.map((m, i) => <span key={m.name}>{i > 0 && ', '}<Link to={`/p/${projectId}/metrics`}>{m.label}</Link></span>)}{current.metrics.length > 0 && current.models.length > 0 && ', '}{current.models.map((m, i) => <span key={m.unique_id}>{i > 0 && ', '}<Link to={`/p/${projectId}/catalog/${encodeURIComponent(m.unique_id)}`}>{m.name}</Link></span>)}. <Link to={`/p/${projectId}/lineage?focus=${encodeURIComponent(`report.${current.slug}`)}`}>Show in lineage</Link></div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
