import { useCallback, useEffect, useMemo, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes, useParams } from 'react-router-dom'
import { api, type Me } from './api'
import Layout from './components/Layout'
import { Loading } from './components/common'
import FailedAction from './components/FailedAction'
import { SessionContext, makeSession } from './components/auth'
import Login from './pages/Login'
import Overview from './pages/Overview'
import Projects from './pages/Projects'
import { RequireRole } from './components/RequireRole'
import { loadOtherPages, page } from './pageLoader'

// Each page is a download of its own, so the first one a person opens does not wait for the code of all the others
const Account = page(() => import('./pages/Account'), 'account')
const Access = page(() => import('./pages/Access'), 'access')
const Audit = page(() => import('./pages/Audit'), 'audit')
const Compliance = page(() => import('./pages/Compliance'), 'compliance')
const RetentionPage = page(() => import('./pages/Retention'), 'retention')
const Deployments = page(() => import('./pages/Deployments'), 'deployments')
const Deploy = page(() => import('./pages/Deploy'), 'deploy')
const Releases = page(() => import('./pages/Releases'), 'releases')
const JobPage = page(() => import('./pages/JobPage'), 'jobs')
const Catalog = page(() => import('./pages/Catalog'), 'catalog')
const Explore = page(() => import('./pages/Explore'), 'metrics')
const Packages = page(() => import('./pages/Packages'), 'packages')
const Quality = page(() => import('./pages/Quality'), 'quality')
const CI = page(() => import('./pages/CI'), 'ci')
const CIRunPage = page(() => import('./pages/CI').then((m) => ({ default: m.CIRunPage })), 'ci')
const Connections = page(() => import('./pages/Connections'), 'connections')
const Develop = page(() => import('./pages/Develop'), 'develop')
const Environments = page(() => import('./pages/Environments'), 'environments')
const Git = page(() => import('./pages/Git'), 'git')
const Domain = page(() => import('./pages/Domain'), 'governance')
const Governance = page(() => import('./pages/Governance'), 'governance')
const Todo = page(() => import('./pages/Todo'), 'todo')
const Contracts = page(() => import('./pages/Contracts'), 'contracts')
const Dashboards = page(() => import('./pages/Dashboards'), 'dashboards')
const Reports = page(() => import('./pages/Reports'), 'reports')
const ContractPage = page(() => import('./pages/ContractPage'), 'contracts')
const DataProducts = page(() => import('./pages/DataProducts'), 'products')
const DataProductPage = page(() => import('./pages/DataProductPage'), 'products')
const Usage = page(() => import('./pages/Usage'), 'usage')
const Deprecations = page(() => import('./pages/Deprecations'), 'deprecations')
const Ingest = page(() => import('./pages/Ingest'), 'ingest')
const JobEdit = page(() => import('./pages/JobEdit'), 'jobs/new')
const JobRunPage = page(() => import('./pages/JobRunPage'), 'jobs/runs')
const JobsHub = page(() => import('./pages/JobsHub'), 'jobs')
const Lineage = page(() => import('./pages/Lineage'), 'lineage')
const NodePage = page(() => import('./pages/NodePage'), 'catalog')
const Onboarding = page(() => import('./pages/Onboarding'), 'welcome')
const Observability = page(() => import('./pages/Observability'), 'observability')
const MonitorPage = page(() => import('./pages/Monitor'), 'monitor')
const Alerts = page(() => import('./pages/Alerts'), 'alerts')
const DataQuality = page(() => import('./pages/DataQuality'), 'data-quality')
const Health = page(() => import('./pages/Health'), 'health')
const Glossary = page(() => import('./pages/Glossary'), 'glossary')
const RunPage = page(() => import('./pages/RunPage'), 'runs')
const Runners = page(() => import('./pages/Runners'), 'runners')
const Sso = page(() => import('./pages/Sso'), 'sso')
const Assignments = page(() => import('./pages/Assignments'), 'assignments')
const Tokens = page(() => import('./pages/Tokens'), 'tokens')
const AiPage = page(() => import('./pages/Ai'), 'ai')
const LimitsPage = page(() => import('./pages/Limits'), 'limits')
const VersionsPage = page(() => import('./pages/Versions'), 'versions')
const SqlPage = page(() => import('./pages/Sql'), 'sql')
const SettingsPage = page(() => import('./pages/Settings'), 'settings')
const Users = page(() => import('./pages/Users'), 'users')

function NotFound() {
  return (
    <div className="panel" style={{ margin: 16 }}>
      <h2>Page not found</h2>
      <p className="hint">This address doesn't match a page. It may be an old link.</p>
      <a href="/">Go to all projects</a>
    </div>
  )
}

/** Old /runs links land on the Run history tab of Jobs. */
function RunsRedirect() {
  const { projectId } = useParams()
  return <Navigate to={`/p/${projectId}/jobs?tab=history`} replace />
}

export default function App() {
  const [me, setMe] = useState<Me | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = useCallback(() => {
    api.get<Me>('/api/auth/me').then((m) => { setMe(m); setError(null) }).catch((e) => setError(e.message))
  }, [])
  useEffect(() => {
    load()
    const onSignedOut = () => load()
    window.addEventListener('eltmo:signed-out', onSignedOut)
    return () => window.removeEventListener('eltmo:signed-out', onSignedOut)
  }, [load])
  const inside = !!me && (!me.auth_enabled || !!me.user)
  useEffect(() => { if (inside) loadOtherPages() }, [inside])
  const session = useMemo(() => (me ? makeSession(me, load) : null), [me, load])

  if (error) return <div className="login"><div className="error">Can't reach the Eltmo server: {error}</div></div>
  if (!me || !session) return <div className="login"><Loading /></div>
  if (me.auth_enabled && !me.user) return <Login me={me} onDone={load} />

  return (
    <SessionContext.Provider value={session}>
      <FailedAction />
      <BrowserRouter>
        <Routes>
          <Route element={<Layout />}>
            <Route path="/" element={<Projects />} />
            <Route path="/login" element={<Navigate to="/" replace />} />
            <Route path="/welcome" element={<RequireRole need="admin"><Onboarding /></RequireRole>} />
            <Route path="/settings" element={<RequireRole need="admin"><SettingsPage /></RequireRole>} />
            <Route path="/account" element={<Account />} />
            <Route path="/users" element={<RequireRole need="admin"><Users /></RequireRole>} />
            <Route path="/audit" element={<RequireRole need="admin"><Audit /></RequireRole>} />
            <Route path="/compliance" element={<RequireRole need="admin"><Compliance /></RequireRole>} />
            <Route path="/retention" element={<RequireRole need="admin"><RetentionPage /></RequireRole>} />
            <Route path="/runners" element={<RequireRole need="admin"><Runners /></RequireRole>} />
            <Route path="/sso" element={<RequireRole need="admin"><Sso /></RequireRole>} />
            <Route path="/assignments" element={<RequireRole need="admin"><Assignments /></RequireRole>} />
            <Route path="/tokens" element={<RequireRole need="admin"><Tokens /></RequireRole>} />
            <Route path="/ai" element={<RequireRole need="admin"><AiPage /></RequireRole>} />
            <Route path="/limits" element={<RequireRole need="admin"><LimitsPage /></RequireRole>} />
            <Route path="/versions" element={<RequireRole need="admin"><VersionsPage /></RequireRole>} />
            <Route path="/p/:projectId/git" element={<RequireRole need="developer"><Git /></RequireRole>} />
            <Route path="/p/:projectId/settings" element={<SettingsPage />} />
            <Route path="/p/:projectId" element={<Navigate to="overview" replace />} />
            <Route path="/p/:projectId/overview" element={<Overview />} />
            <Route path="/p/:projectId/connections" element={<RequireRole need="admin"><Connections /></RequireRole>} />
            <Route path="/p/:projectId/catalog" element={<Catalog />} />
            <Route path="/p/:projectId/catalog/:uid" element={<NodePage />} />
            <Route path="/p/:projectId/lineage" element={<Lineage />} />
            <Route path="/p/:projectId/develop" element={<RequireRole need="developer"><Develop /></RequireRole>} />
            <Route path="/p/:projectId/ci" element={<CI />} />
            <Route path="/p/:projectId/ci/:ciId" element={<CIRunPage />} />
            <Route path="/p/:projectId/quality" element={<Quality />} />
            <Route path="/p/:projectId/packages" element={<Packages />} />
            <Route path="/p/:projectId/metrics" element={<Explore />} />
            <Route path="/p/:projectId/ingest" element={<Ingest />} />
            <Route path="/p/:projectId/runs" element={<RunsRedirect />} />
            <Route path="/p/:projectId/runs/:runId" element={<RunPage />} />
            <Route path="/p/:projectId/jobs" element={<JobsHub />} />
            <Route path="/p/:projectId/environments" element={<Environments />} />
            <Route path="/p/:projectId/deployments" element={<Deployments />} />
            <Route path="/p/:projectId/deploy" element={<Deploy />} />
            <Route path="/p/:projectId/releases" element={<Releases />} />
            <Route path="/p/:projectId/jobs/:jobId" element={<JobPage />} />
            <Route path="/p/:projectId/access" element={<RequireRole need="admin"><Access /></RequireRole>} />
            <Route path="/p/:projectId/jobs/new" element={<RequireRole need="developer"><JobEdit /></RequireRole>} />
            <Route path="/p/:projectId/jobs/:jobId/edit" element={<RequireRole need="developer"><JobEdit /></RequireRole>} />
            <Route path="/p/:projectId/jobs/runs/:jobRunId" element={<JobRunPage />} />
            <Route path="/p/:projectId/monitor" element={<MonitorPage />} />
            <Route path="/p/:projectId/observability" element={<Observability />} />
            <Route path="/p/:projectId/alerts" element={<Alerts />} />
            <Route path="/p/:projectId/health" element={<Health />} />
            <Route path="/p/:projectId/data-quality" element={<DataQuality />} />
            <Route path="/p/:projectId/sql" element={<RequireRole need="viewer" allowConsumer><SqlPage /></RequireRole>} />
            <Route path="/p/:projectId/glossary" element={<Glossary />} />
            <Route path="/p/:projectId/governance" element={<Governance />} />
            <Route path="/p/:projectId/todo" element={<Todo />} />
            <Route path="/p/:projectId/governance/domains/:name" element={<Domain />} />
            <Route path="/p/:projectId/contracts" element={<Contracts />} />
            <Route path="/p/:projectId/reports" element={<Reports />} />
            <Route path="/p/:projectId/dashboards" element={<Dashboards />} />
            <Route path="/p/:projectId/contracts/:name" element={<ContractPage />} />
            <Route path="/p/:projectId/products" element={<DataProducts />} />
            <Route path="/p/:projectId/products/:name" element={<DataProductPage />} />
            <Route path="/p/:projectId/usage" element={<RequireRole need="developer"><Usage /></RequireRole>} />
            <Route path="/p/:projectId/deprecations" element={<Deprecations />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </SessionContext.Provider>
  )
}
