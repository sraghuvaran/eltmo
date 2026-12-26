import { Suspense, useEffect, useRef, useState, type ReactNode } from 'react'
import { Link, NavLink, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, envChangeWasAuto, getEnv, ownWorkPage, OWN_WORK_PAGES, getEnvChoice, setEnv, setAutoEnv, setLockedInstall, type Environment, type Project, type Role } from '../api'
import Icon from './Icon'
import BranchPicker from './BranchPicker'
import SearchPalette from './SearchPalette'
import { HelpDrawer, PageTip } from './help'
import { SessionContext, scopedSession, useSession } from './auth'
import { Loading, useApi } from './common'
import { PublicUrlBanner } from './publicurl'
import UpgradeBanner from './UpgradeBanner'
import { PageBoundary } from './PageBoundary'

const REPO = 'https://github.com/sraghuvaran/eltmo'
// [path, label, icon, minimum role]
const ORDER: Record<string, number> = { production: 0, staging: 1, development: 2 }
// what a Consumer (a business user, Production only) can open
const CONSUMER_PAGES = ['catalog', 'lineage', 'sql', 'metrics', 'reports', 'dashboards', 'glossary', 'monitor', 'data-quality', 'observability', 'health', 'alerts', 'governance', 'contracts', 'products', 'deprecations']
// A locked Staging or Production install hides these from everyone except admins.
// What each role sees per environment is set in Access > Pages in the menu (defaults come from the server).
// pages for the whole project, not for one environment
const SETUP_PAGES = ['access', 'connections', 'settings', 'environments']
const LOCKED_HIDE = ['develop', 'ingest', 'quality', 'git', 'deploy', 'ci']
type Item = [string, string, string, Role]
// The seven areas of the top bar, in the order a developer works; the pages of the open one are in the pane on the left.
// The first page a person may open is where the area leads.
const AREAS: { title: string; icon: string; items: Item[] }[] = [
  { title: 'Home', icon: 'home', items: [['overview', 'Home', 'home', 'viewer']] },
  { title: 'Build', icon: 'code', items: [['develop', 'Develop', 'code', 'developer'], ['git', 'Git', 'branch', 'developer'], ['ingest', 'Ingestion', 'download', 'viewer'], ['quality', 'Code quality', 'check', 'viewer']] },
  { title: 'Run', icon: 'clock', items: [['jobs', 'Jobs', 'clock', 'viewer'], ['deploy', 'Deploy', 'rocket', 'viewer'], ['releases', 'Releases', 'flag', 'viewer'], ['ci', 'PR checks', 'check', 'developer']] },
  { title: 'Discover', icon: 'book', items: [['catalog', 'Catalog', 'book', 'viewer'], ['lineage', 'Lineage', 'graph', 'viewer'], ['sql', 'SQL', 'terminal', 'viewer'], ['metrics', 'Explore', 'trend', 'viewer'], ['reports', 'Reports', 'chart', 'viewer'], ['dashboards', 'Dashboards', 'gauge', 'viewer'], ['glossary', 'Glossary', 'bookmark', 'viewer']] },
  { title: 'Monitor', icon: 'pulse', items: [['monitor', 'Issues', 'alert', 'viewer'], ['data-quality', 'Data quality', 'shield', 'viewer'], ['observability', 'Observability', 'eye', 'viewer'], ['health', 'Health and cost', 'heart', 'viewer'], ['alerts', 'Alerts and SLAs', 'bell', 'viewer']] },
  { title: 'Govern', icon: 'shield', items: [['governance', 'Governance', 'lock', 'viewer'], ['todo', 'To do', 'check', 'viewer'], ['contracts', 'Data contracts', 'file', 'viewer'], ['products', 'Data products', 'package', 'viewer'], ['usage', 'Usage', 'eye', 'developer'], ['deprecations', 'Deprecations', 'alert', 'viewer']] },
  { title: 'Setup', icon: 'settings', items: [['environments', 'Environments', 'layers', 'viewer'], ['connections', 'Connections', 'plug', 'admin'], ['packages', 'Packages', 'package', 'viewer'], ['access', 'Access', 'users', 'admin'], ['settings', 'Settings', 'settings', 'viewer']] },
]
// pages that open from another page: which menu entry they belong to
const BELONGS_TO: Record<string, string> = { runs: 'jobs', 'job-runs': 'jobs', deployments: 'deploy' }
const ADMIN_PAGES: [string, string, string][] = [
  ['/users', 'Users', 'users'], ['/assignments', 'Project assignments', 'link'], ['/sso', 'Sign-in', 'login'], ['/tokens', 'API tokens', 'key'],
  ['/ai', 'AI', 'sparkle'], ['/limits', 'Usage and limits', 'gauge'], ['/audit', 'Audit log', 'list'], ['/compliance', 'Compliance reports', 'shield'], ['/retention', 'Data retention', 'clock'],
  ['/versions', 'Versions and upgrades', 'package'], ['/runners', 'Runners and backups', 'server'],
]

/** A button that opens a panel below it; closes on a click outside, Escape, or going to another page. */
function Popover({ label, className, trigger, children }: { label: string; className?: string; trigger: ReactNode; children: ReactNode }) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const { pathname } = useLocation()
  useEffect(() => { setOpen(false) }, [pathname])
  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false) }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', away)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', away); document.removeEventListener('keydown', esc) }
  }, [open])
  return (
    <div className={'pop' + (className ? ' ' + className : '')} ref={ref}>
      <button type="button" className="pop-btn" aria-label={label} title={label} aria-haspopup="true" aria-expanded={open} onClick={() => setOpen((o) => !o)}>{trigger}</button>
      {open && <div className="pop-panel">{children}</div>}
    </div>
  )
}

const PANE_KEY = 'eltmo.pane'
const WIDE_FROM = 1360

/** Is the pane of pages narrow? What the person chose, else by the width of the window: small laptops get the narrow one. */
function useNarrowPane(): [boolean, () => void] {
  const [chosen, setChosen] = useState(() => localStorage.getItem(PANE_KEY))
  const [small, setSmall] = useState(() => window.innerWidth < WIDE_FROM)
  useEffect(() => {
    const query = window.matchMedia(`(max-width: ${WIDE_FROM - 1}px)`)
    const follow = () => setSmall(query.matches)
    query.addEventListener('change', follow)
    return () => query.removeEventListener('change', follow)
  }, [])
  const narrow = chosen ? chosen === 'narrow' : small
  const toggle = () => {
    const next = narrow ? 'wide' : 'narrow'
    localStorage.setItem(PANE_KEY, next)
    setChosen(next)
  }
  return [narrow, toggle]
}

export default function Layout() {
  const { projectId } = useParams()
  const [modeTick, setModeTick] = useState(0)
  const navigate = useNavigate()
  const location = useLocation()
  const { data: projects } = useApi<Project[]>('/api/projects', [projectId, location.pathname.endsWith('/overview')])
  // the detail call also prepares a developer's own workspace on first visit
  const session = useSession()
  const { me, user, refresh } = session
  const [choice, setChoice] = useState(() => getEnvChoice(projectId))
  useEffect(() => {
    const sync = () => setChoice(getEnvChoice(projectId))
    sync()
    window.addEventListener('eltmo:env', sync)
    return () => window.removeEventListener('eltmo:env', sync)
  }, [projectId])
  const { data: envs, error: envsError } = useApi<Environment[]>(projectId ? `/api/projects/${projectId}/environments` : null, [projectId, location.pathname.endsWith('/environments')])
  const deployEnvs = (envs ?? []).filter((e) => e.kind !== 'development')
  // The server lists only the environments this person may see; a consumer sees Production alone.
  const projectRole = projects?.find((p) => String(p.id) === projectId)?.my_role
  const isConsumer = !!me.auth_enabled && (projectRole ?? user.role) === 'consumer'
  const devEnv = (envs ?? []).find((e) => e.kind === 'development')
  const pickable = (envs ?? []).slice().sort((a, b) => ORDER[a.kind] - ORDER[b.kind])
  // automatic choice: developers start in Development; everyone else in Production (else Staging, if deployed)
  const wantsDev = !isConsumer && !!devEnv && (!me.auth_enabled || ['developer', 'admin'].includes(projectRole ?? user.role))
  const deployed = deployEnvs.find((e) => e.kind === 'production' && e.state_at) ?? deployEnvs.find((e) => e.kind === 'staging' && e.state_at)
    ?? deployEnvs.find((e) => e.kind === 'production')
  const lockedTo = me.locked_environment ?? null
  setLockedInstall(!!lockedTo)
  if (projectId && envs) setAutoEnv(projectId, wantsDev || lockedTo === 'development' ? '' : deployed ? String(deployed.id) : deployEnvs[0] ? String(deployEnvs[0].id) : '')
  useEffect(() => {
    // forget a picked environment that was deleted or that this person may not see
    if (!projectId || !envs || !choice) return
    const ok = choice === 'dev' ? !!devEnv && !isConsumer : deployEnvs.some((e) => String(e.id) === choice)
    if (!ok) { localStorage.removeItem(`eltmo.env.${projectId}`); window.dispatchEvent(new Event('eltmo:env')) }
  }, [envs, choice, projectId, deployEnvs, devEnv, isConsumer])
  // wait for the environment list so the first project request already carries the right environment. Someone who picked
  // one needs no list to know it (a locked install ignores the pick)
  const envsLoaded = !projectId || envs !== null || !!envsError
  const envsReady = envsLoaded || (!!choice && !lockedTo)
  const envId = projectId ? getEnv(projectId) : ''
  // Develop, Git, Deploy and the like ignore the picker (api.ts), so the project is fetched again when crossing over
  const ownWork = !!projectId && ownWorkPage(projectId, location.pathname)
  const pageEnv = ownWork ? '' : envId
  const { data: current, error: projectErr, reload: reloadProject } = useApi<Project>(projectId && envsReady ? `/api/projects/${projectId}` : null, [projectId, pageEnv, modeTick, envsReady, choice])
  // a job, job run or run belongs to one environment: when the person picks another, go back to the list for it
  const prevEnv = useRef<string | null>(null)
  useEffect(() => {
    const before = prevEnv.current
    prevEnv.current = envId
    if (before === null || before === envId || envChangeWasAuto() || !projectId) return
    const m = location.pathname.match(new RegExp(`^/p/${projectId}/(jobs|runs)/(?!new$).+`))
    if (m) navigate(m[1] === 'runs' ? `/p/${projectId}/jobs?tab=history` : `/p/${projectId}/jobs`, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [envId])
  // Switching to Staging, Production and the like pulls the latest code of its branch, so nobody has to pull by hand
  type Pull = { state: 'pulling' | 'updated' | 'current' | 'busy' | 'offline' | 'none'; head?: string; subject?: string }
  const [pull, setPull] = useState<Pull | null>(null)
  const [pullTick, setPullTick] = useState(0)
  useEffect(() => {
    const target = deployEnvs.find((e) => String(e.id) === envId)
    if (!projectId || !envsLoaded || !target || isConsumer) { setPull(null); return }
    let live = true
    setPull({ state: 'pulling' })
    api.post<Pull>(`/api/environments/${target.id}/refresh`, {})
      .then((r) => { if (!live) return; setPull(r); if (r.state === 'updated') { setPullTick((n) => n + 1); reloadProject() } })
      .catch(() => { if (live) setPull(null) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, envId, envsLoaded, isConsumer])
  // pages that change the branch or commit (Git, Deploy) announce it so the branch picker follows
  const [gitTick, setGitTick] = useState(0)
  // Reports need a program of their own that takes a moment to start: someone who used them lately gets it started
  // when they open the project, not when they open a report
  const early = !!projectId && !!current && !ownWork && !location.pathname.endsWith('/reports')
  useEffect(() => {
    if (!early || !projectId || Date.now() - Number(localStorage.getItem(`eltmo.reports.${projectId}`) ?? 0) > 30 * 86400_000) return
    const timer = setTimeout(() => { api.get(`/api/projects/${projectId}/reports`).catch(() => undefined) }, 500)
    return () => clearTimeout(timer)
  }, [early, projectId, envId])

  useEffect(() => {
    const bump = () => setGitTick((n) => n + 1)
    window.addEventListener('eltmo:git', bump)
    return () => window.removeEventListener('eltmo:git', bump)
  }, [])
  const { data: git } = useApi<{ is_repo: boolean; branch?: string; files?: unknown[] }>(
    projectId && !isConsumer ? `/api/projects/${projectId}/git/status` : null, [location.pathname, modeTick, gitTick],
  )
  const [search, setSearch] = useState(false)
  const [help, setHelp] = useState(false)
  const { data: pageAccess } = useApi<{ hidden: Record<string, Record<string, string[]>> }>(
    projectId && envsReady ? `/api/projects/${projectId}/page-access` : null, [projectId, envsReady, location.pathname.endsWith('/access')],
  )
  // inside a project, permissions follow the caller's role there (and in the environment they view)
  // Project setup pages (Access, Connections, Settings, Environments) belong to the whole project: they answer to the
  // person's project role, whatever environment is picked
  const setupRole = current?.my_roles?.project && current.my_roles.project !== 'none' ? current.my_roles.project : projectRole
  const onSetupPage = SETUP_PAGES.some((p) => location.pathname.startsWith(`/p/${projectId}/${p}`))
  const scoped = projectId && current && String(current.id) === projectId ? scopedSession(session, onSetupPage ? setupRole ?? current.my_role : current.my_role, setupRole ?? current.my_role) : session
  const canSetup = projectId ? scopedSession(session, setupRole ?? current?.my_role).can : session.can
  const can = projectId ? scoped.can : session.can
  // the project's own Development environment is not a deployed environment: only staging/production switch the app to read-only viewing
  const viewingEnv = current?.environment && current.environment.kind !== 'development' ? current.environment : null
  // what the picker shows, also on pages that ignore it
  const pickedEnv = deployEnvs.find((e) => String(e.id) === envId) ?? null
  // pages hidden for this person's role in the environment they view (admins can change this in Access)
  const viewerRole = !me.auth_enabled ? 'admin' : (current?.my_role ?? projectRole ?? user.role)
  const viewerIsAdmin = viewerRole === 'admin'
  const hiddenIn = (key: unknown): string[] => pageAccess?.hidden?.[String(key)]?.[viewerRole] ?? []
  // pages that ignore the picker follow Development's row; the rest follow the picked environment
  const hiddenHere: string[] = [
    ...hiddenIn(pickedEnv?.id ?? devEnv?.id).filter((p) => !OWN_WORK_PAGES.includes(p)),
    ...hiddenIn(devEnv?.id).filter((p) => OWN_WORK_PAGES.includes(p)),
  ]
  const allowed = (i: Item) => (isConsumer ? CONSUMER_PAGES.includes(i[0]) : (SETUP_PAGES.includes(i[0]) ? canSetup : can)(i[3]))
    && !(lockedTo && lockedTo !== 'development' && !viewerIsAdmin && LOCKED_HIDE.includes(i[0])) && !hiddenHere.includes(i[0])
  const areas = projectId ? AREAS.map((a) => ({ ...a, items: a.items.filter(allowed) })).filter((a) => a.items.length) : []
  const page = projectId ? location.pathname.slice(`/p/${projectId}/`.length).split('/')[0] : ''
  const entry = BELONGS_TO[page] ?? page
  const area = areas.find((a) => a.items.some(([path]) => path === entry))
  const isAdmin = !!me.auth_enabled && can('admin')
  const onAdminPage = !projectId && ADMIN_PAGES.some(([to]) => location.pathname.startsWith(to))
  // developers always work on their own branch in their own workspace; viewers see main, read-only
  const devMode = !me.auth_enabled || can('developer')
  const { data: branches } = useApi<{ local: string[]; remote_only: string[]; protected?: Record<string, string> }>(
    projectId && devMode && git?.is_repo ? `/api/projects/${projectId}/git/branches` : null, [projectId, modeTick, git?.branch, gitTick],
  )
  const [switching, setSwitching] = useState(false)
  const [switchError, setSwitchError] = useState('')
  const switchBranch = async (name: string) => {
    setSwitching(true)
    setSwitchError('')
    try {
      await api.post(`/api/projects/${projectId}/git/switch`, { name })
      setModeTick((n) => n + 1)
    } catch (e) {
      setSwitchError(e instanceof Error ? e.message : String(e))
    } finally {
      setSwitching(false)
    }
  }
  const signOut = async () => {
    await api.post('/api/auth/logout')
    refresh()
  }

  // a consumer's home is the catalog; they cannot open the other pages
  useEffect(() => {
    if (projectId && isConsumer && !CONSUMER_PAGES.some((p) => location.pathname.startsWith(`/p/${projectId}/${p}`))) {
      navigate(`/p/${projectId}/catalog`, { replace: true })
    }
  }, [projectId, isConsumer, location.pathname, navigate])

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setSearch((s) => !s)
      } else if (e.key === '?' && !e.metaKey && !e.ctrlKey && !/^(input|textarea|select)$/i.test((e.target as HTMLElement)?.tagName ?? '') && !(e.target as HTMLElement)?.isContentEditable) {
        setHelp((h) => !h)
      }
    }
    const onHelp = () => setHelp(true)
    window.addEventListener('keydown', onKey)
    window.addEventListener('eltmo:help', onHelp)
    return () => {
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('eltmo:help', onHelp)
    }
  }, [])

  const projectSelect = (
    <select
      aria-label="Project" className="project-select"
      value={projectId ?? ''}
      onChange={(e) => navigate(e.target.value ? `/p/${e.target.value}/overview` : '/')}
    >
      {can('admin') && <option value="">All projects</option>}
      {projects?.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
    </select>
  )
  const pageLink = ([path, label, icon]: Item) => (
    <NavLink key={path} to={`/p/${projectId}/${path}`} className={path === entry ? 'active' : ''}>
      <Icon name={icon} size={16} /> <span>{label}</span>
      {path === 'git' && !!git?.files?.length && <i className="count">{git.files.length}</i>}
    </NavLink>
  )
  // every page the person can open, grouped: the "All pages" panel, and "More" on a phone
  const allPages = projectId ? (
    <>
      <div className="all-project">{projectSelect}</div>
      {areas.map((a) => (
        <div key={a.title} className="all-group"><div className="all-title">{a.title}</div>{a.items.map(pageLink)}</div>
      ))}
    </>
  ) : (
    <div className="all-group">
      <NavLink to="/" end><Icon name="folder" size={15} /> <span>Projects</span></NavLink>
      {(!me.auth_enabled || can('admin')) && <NavLink to="/settings"><Icon name="settings" size={15} /> <span>Settings</span></NavLink>}
      {!me.auth_enabled && <NavLink to="/ai"><Icon name="sparkle" size={15} /> <span>AI</span></NavLink>}
      {isAdmin && ADMIN_PAGES.map(([to, label, icon]) => <NavLink key={to} to={to}><Icon name={icon} size={15} /> <span>{label}</span></NavLink>)}
    </div>
  )
  const ownBranch = !!projectId && !!git?.is_repo && can('developer') && !viewingEnv
  const pullNote = pickedEnv && pull && pull.state !== 'none' ? (
    <small role="status" data-pull={pull.state}>
      {pull.state === 'pulling' ? 'Pulling the latest code…'
        : pull.state === 'updated' ? `Updated to ${pull.head}${pull.subject ? `: ${pull.subject}` : ''}`
        : pull.state === 'current' ? `Up to date (${pull.head})`
        : pull.state === 'busy' ? 'A job is running here, so the code was not pulled'
        : 'Could not reach the remote; showing the last pull'}
    </small>
  ) : null
  // on a phone the four areas people check most sit in a bar at the bottom
  const phoneAreas = ['Home', 'Run', 'Discover', 'Monitor', 'Govern'].map((t) => areas.find((a) => a.title === t)).filter((a) => !!a).slice(0, 4)
  const [narrowPane, togglePane] = useNarrowPane()
  // on a phone the pane is a row under the top bar that scrolls sideways: keep the open page in sight
  const subRow = useRef<HTMLElement>(null)
  useEffect(() => {
    const row = subRow.current, on = row?.querySelector<HTMLElement>('a.active')
    if (row && on) row.scrollLeft = on.offsetLeft - row.offsetLeft - 24
  }, [location.pathname, area?.title])
  const subPages = area && area.items.length > 1 ? area.items : []

  return (
    <div className="app">
      <header className="topbar">
        <UpgradeBanner />
        {me.public_demo && (
          <div className="demo-banner">
            Public demo with sample data. You can look and query, not change anything.{' '}
            <a href={REPO} target="_blank" rel="noreferrer">Run your own</a>
          </div>
        )}
        <div className="top-row">
          <button type="button" className="brand" onClick={() => navigate('/')} aria-label="Eltmo, all projects"><img src="/mark.svg" alt="" /> <span>Eltmo</span></button>
          {(projectId || !!projects?.length) && projectSelect}
          <nav className="areas" aria-label="Areas">
            {projectId ? areas.map((a) => (
              <Link key={a.title} to={`/p/${projectId}/${a.items[0][0]}`} className={a === area ? 'active' : ''} aria-current={a === area ? 'true' : undefined}>{a.title}</Link>
            )) : (
              <>
                <NavLink to="/" end>Projects</NavLink>
                {(!me.auth_enabled || can('admin')) && <NavLink to="/settings">Settings</NavLink>}
                {isAdmin && <Link to="/users" className={onAdminPage ? 'active' : ''}>Admin</Link>}
              </>
            )}
          </nav>
          <div className="top-tools">
            {projectId && <button type="button" className="tool" onClick={() => setSearch(true)} aria-label="Find anything" title="Search models, columns and docs (⌘K)"><Icon name="search" size={16} /></button>}
            {ownBranch && (devMode ? (
              <div className="branch-pick" title="Your own branch. Pick another to switch; uncommitted changes come along. The environment does not change it.">
                <BranchPicker current={git?.branch ?? ''} branches={branches} disabled={switching} onSwitch={switchBranch}
                  onDelete={async (name) => { await api.post(`/api/projects/${projectId}/git/branch/delete`, { name, local: true, remote: false, force: false }); setGitTick((n) => n + 1) }} />
                {!!git?.files?.length && <button type="button" className="count" onClick={() => navigate(`/p/${projectId}/git`)} title="Uncommitted files: review changes">{git.files.length}</button>}
              </div>
            ) : (
              <div className="branch-chip" title="The shared main branch, read-only"><Icon name="branch" size={14} /> <span className="mono">{git?.branch}</span></div>
            ))}
            {projectId && !ownBranch && !isConsumer && viewingEnv?.branch && (
              <div className="branch-chip" title={`${viewingEnv.name} runs the code on this branch. Your own branch is not affected.`}><Icon name="branch" size={14} /> <span className="mono">{viewingEnv.branch}</span></div>
            )}
            {projectId && pickable.length > 0 && (!isConsumer || pickable.length > 1) && !lockedTo && (
              <div className={'env-pick env-' + (pickedEnv?.kind ?? 'development')}>
                <span className="env-dot" aria-hidden="true" />
                <select id="env-picker" aria-label="Environment" value={envId || 'dev'} disabled={pickable.length < 2}
                  title="Data pages (Catalog, Lineage, SQL, Monitor, Govern), Jobs and Runs follow this. Develop, Git and Deploy always show your own work or every environment. Production is what the business sees."
                  onChange={(e) => setEnv(projectId, e.target.value === 'dev' ? '' : e.target.value)}>
                  {pickable.map((e) => (
                    <option key={e.id} value={e.kind === 'development' ? 'dev' : String(e.id)}>
                      {e.name}{e.kind === 'development' || e.state_at ? '' : ' (not built yet)'}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {projectId && (lockedTo || isConsumer) && !(isConsumer && pickable.length > 1 && !lockedTo) && (
              <div className={'env-pick static env-' + (isConsumer ? 'production' : envs?.[0]?.kind ?? lockedTo)}
                title={isConsumer ? 'Read-only' : lockedTo === 'development' ? 'This install is where code is written' : 'This install is read-only for code; admins manage jobs and settings'}>
                <span className="env-dot" aria-hidden="true" />{isConsumer ? 'Production' : lockedTo === 'development' ? 'Development' : envs?.[0]?.name ?? lockedTo}
              </div>
            )}
            <Popover label="All pages" className="all-pages" trigger={<Icon name="list" size={16} />}>{allPages}</Popover>
            <Popover label="Your account" className="user-menu" trigger={me.auth_enabled ? <span className="avatar">{(user.name || user.username).slice(0, 1).toUpperCase()}</span> : <Icon name="user" size={16} />}>
              {me.auth_enabled && (
                <div className="who"><b>{user.name || user.username}</b>
                  <small>{projectId && current?.my_role && current.my_role !== user.role ? `${current.my_role} here, ${user.role} elsewhere` : user.role}</small></div>
              )}
              {me.auth_enabled && <NavLink to="/account"><Icon name="user" size={15} /> <span>Your account</span></NavLink>}
              <button type="button" onClick={() => setHelp(true)}><Icon name="help" size={15} /> <span>Help</span> <kbd>?</kbd></button>
              {can('admin') && <NavLink to="/welcome"><Icon name="flag" size={15} /> <span>Setup guide</span></NavLink>}
              {me.auth_enabled && <button type="button" onClick={signOut}><Icon name="logout" size={15} /> <span>Sign out</span></button>}
              <small className="foot">dbt Core{current?.artifacts.dbt_version ? ` ${current.artifacts.dbt_version}` : ''}{current ? `, ${current.artifacts.adapter_type ?? 'not built yet'}${current.target ? ` (${current.target})` : ''}` : ''}</small>
            </Popover>
          </div>
        </div>
        {projectId && devMode && switchError && <div className="branch-error" role="alert">{switchError}</div>}
      </header>
      {(subPages.length > 0 || onAdminPage) && (
        <div className={'pane' + (narrowPane ? ' narrow' : '')}>
          <nav ref={subRow} aria-label={onAdminPage ? 'Admin' : area?.title ?? 'Pages'}>
            {onAdminPage ? ADMIN_PAGES.map(([to, label, icon]) => <NavLink key={to} to={to}><Icon name={icon} size={16} /> <span>{label}</span></NavLink>)
              : subPages.map(pageLink)}
          </nav>
          <button type="button" className="pane-size" onClick={togglePane} aria-label={narrowPane ? 'Widen the menu' : 'Narrow the menu'} title={narrowPane ? 'Widen the menu' : 'Narrow the menu'}>
            <Icon name="sidebar" size={16} />
          </button>
        </div>
      )}
      <main className="main" key={`${projectId}:${pageEnv}:${modeTick}`}>
        {!isConsumer && current?.read_only && current.environment && (
          <div className={'env-banner env-' + current.environment.kind}>
            <Icon name="layers" size={14} />
            <span>
              Viewing <b>{current.environment.name}</b>: branch <span className="mono">{current.environment.branch ?? 'main checkout'}</span>,
              connection <span className="mono">{current.environment.target ?? 'default'}</span>. Read-only; it shows what this environment's jobs last built.
            </span>
            {pullNote}
          </div>
        )}
        <PageTip />
        <SessionContext.Provider value={scoped}>
          <PublicUrlBanner />
          {projectId && !current && projectErr ? (
            <div className="panel" style={{ margin: 16 }}>
              <h2>Can't open this project</h2>
              <div className="error">{projectErr}</div>
              <p className="hint">It may have been removed, or you may not have access to it.</p>
              <div className="row"><button onClick={reloadProject}>Try again</button><button className="ghost" onClick={() => navigate('/')}>All projects</button></div>
            </div>
          ) : envsReady ? (
            <PageBoundary key={location.pathname + ':' + pullTick}><Suspense fallback={<Loading />}><Outlet context={{ project: current ?? undefined }} /></Suspense></PageBoundary>
          ) : <Loading />}
        </SessionContext.Provider>
      </main>
      {projectId && (
        <div className="phone-bar">
          {phoneAreas.map((a) => (
            <Link key={a.title} to={`/p/${projectId}/${a.items[0][0]}`} className={a === area ? 'active' : ''}><Icon name={a.icon} size={20} />{a.title}</Link>
          ))}
          <Popover label="More pages" className="more-pages" trigger={<><Icon name="list" size={20} />More</>}>{allPages}</Popover>
        </div>
      )}
      {help && <HelpDrawer onClose={() => setHelp(false)} />}
      {search && projectId && <SearchPalette projectId={projectId} onClose={() => setSearch(false)} />}
    </div>
  )
}
