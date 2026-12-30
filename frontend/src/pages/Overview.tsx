import { useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Project, type RunSummary } from '../api'
import Icon from '../components/Icon'
import { RunConsole } from '../components/RunConsole'
import { ErrorBox, Status, fmtSecs, fmtTime, useApi, Pending } from '../components/common'
import { useSession } from '../components/auth'
import { ActionBar } from '../components/ui'

interface Health {
  built: boolean
  counts?: Record<string, number>
  layers?: Record<string, number>
  coverage?: { models_documented_pct: number; columns_documented_pct: number; models_tested_pct: number; contracts: number }
  tests?: { passing: number; failing: number; warning: number; not_run: number }
  failing?: { unique_id: string; status: string; started_at: string }[]
  warnings?: { unique_id: string; status: string }[]
  never_run?: number
  runs: { runs: number; succeeded: number; failed: number; avg_elapsed: number | null; last_run_at: string | null }
  last_runs: RunSummary[]
  models: { unique_id: string; name: string; layer: string; state: ModelState }[]
  problems: { count: number; first: { unique_id: string; name: string; resource_type: string; reason: string; affects: number } | null }
  loads: { rows: number; pipelines: { name: string; status: string; age_minutes: number | null }[] } | null
  job_runs: { id: number; job_name: string; status: string; started_at: string | null; queued_at: string; elapsed: number | null }[]
}
type ModelState = 'healthy' | 'failing' | 'affected' | 'warning' | 'unknown'
interface Conns { connections: { name: string }[] }

const QUICK: { label: string; icon: string; body: Record<string, unknown>; hint: string }[] = [
  { label: 'Build everything', icon: 'play', body: { command: 'build', refresh_catalog: true }, hint: 'Run and test all models, seeds and snapshots in DAG order' },
  { label: 'Run tests', icon: 'check', body: { command: 'test' }, hint: 'Run all data and unit tests' },
  { label: 'Refresh docs', icon: 'refresh', body: { command: 'docs generate' }, hint: 'Update the catalog with warehouse column types and row counts' },
  { label: 'Load seeds', icon: 'upload', body: { command: 'seed' }, hint: 'Load CSV files in seeds/ into the warehouse' },
  { label: 'Check freshness', icon: 'history', body: { command: 'source freshness' }, hint: 'Check how recently each source was loaded' },
]

const plural = (n: number, one: string, many = one + 's') => `${n.toLocaleString()} ${n === 1 ? one : many}`
const NUMBER = ['No', 'One', 'Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine']
const KIND: Record<string, string> = { model: 'model', source: 'source', seed: 'seed', snapshot: 'snapshot' }

const STATES: { state: ModelState; label: string }[] = [
  { state: 'healthy', label: 'Healthy' }, { state: 'failing', label: 'Failing' }, { state: 'affected', label: 'Reads from a failure' },
  { state: 'warning', label: 'Warning' }, { state: 'unknown', label: 'Not checked yet' },
]
// in the order data flows; other folders follow by name
const LAYERS = ['staging', 'intermediate', 'marts']

/** Every model as a square, grouped by folder. A very large project shows one bar per folder instead. */
function ModelMap({ models, projectId }: { models: Health['models']; projectId: string }) {
  const layers = [...new Set(models.map((m) => m.layer))].sort((a, b) => {
    const [x, y] = [LAYERS.indexOf(a), LAYERS.indexOf(b)]
    return (x < 0 ? 99 : x) - (y < 0 ? 99 : y) || a.localeCompare(b)
  })
  const squares = models.length <= 400
  const healthy = models.filter((m) => m.state === 'healthy').length
  const shown = STATES.filter((s) => models.some((m) => m.state === s.state))
  return (
    <section className="panel home-models">
      <h2>Models</h2>
      <div className="big">{healthy.toLocaleString()}<span> of {models.length.toLocaleString()} healthy</span></div>
      {layers.map((l) => {
        const mine = models.filter((m) => m.layer === l)
        return (
          <div key={l} className="layer">
            <div className="spread"><span>{l[0].toUpperCase() + l.slice(1)}</span><span>{mine.length.toLocaleString()}</span></div>
            {squares ? (
              <div className="squares">
                {mine.map((m) => (
                  <Link key={m.unique_id} to={`/p/${projectId}/catalog/${encodeURIComponent(m.unique_id)}`} className={`sq sq-${m.state}`}
                    title={`${m.name}: ${STATES.find((s) => s.state === m.state)!.label.toLowerCase()}`} aria-label={`${m.name}, ${STATES.find((s) => s.state === m.state)!.label.toLowerCase()}`} />
                ))}
              </div>
            ) : (
              <div className="layer-bar">
                {STATES.map((s) => { const n = mine.filter((m) => m.state === s.state).length; return n ? <i key={s.state} className={`sq-${s.state}`} style={{ flex: n }} title={`${n} ${s.label.toLowerCase()}`} /> : null })}
              </div>
            )}
          </div>
        )
      })}
      <div className="key">{shown.map((s) => <span key={s.state}><i className={`sq sq-${s.state}`} />{s.label}</span>)}</div>
    </section>
  )
}

function Coverage({ label, value }: { label: string; value: number }) {
  return (
    <div className="cover">
      <div className="spread"><span>{label}</span><b>{Math.round(value)}%</b></div>
      <div className="meter"><div style={{ width: `${value}%` }} /></div>
    </div>
  )
}

export default function Overview() {
  const { can } = useSession()
  const { projectId } = useParams()
  const navigate = useNavigate()
  const base = `/api/projects/${projectId}`
  const { data: p, error, reload: reloadProject } = useApi<Project>(base)
  const { data: h, error: hErr, reload } = useApi<Health>(`${base}/health`)
  const { data: conns } = useApi<Conns>(`${base}/connections`)
  const [runId, setRunId] = useState<number | null>(null)
  const [runError, setRunError] = useState<string | null>(null)
  if (error) return <ErrorBox error={error} />
  if (!p || !h) return <Pending error={error || hErr} />

  const start = async (body: Record<string, unknown>) => {
    setRunError(null)
    try {
      setRunId((await api.post<{ id: number }>(`${base}/runs`, body)).id)
    } catch (e) {
      setRunError((e as Error).message)
    }
  }
  const steps = [
    { done: !!conns?.connections.length, label: 'Connect a warehouse', detail: 'Add a PostgreSQL or DuckDB target', action: () => navigate(`/p/${projectId}/connections`), cta: 'Add connection' },
    ...(p.has_packages ? [{ done: !!p.packages_installed, label: 'Install packages', detail: 'Run dbt deps for packages.yml', action: () => start({ command: 'deps' }), cta: 'Run deps' }] : []),
    { done: h.built && (h.runs.runs ?? 0) > 0, label: 'Build the project', detail: 'Creates every model in the warehouse and runs tests', action: () => start({ command: 'build', refresh_catalog: true }), cta: 'Build now' },
    { done: p.artifacts['catalog.json'].exists, label: 'Generate docs', detail: 'Adds column types and row counts to the catalog', action: () => start({ command: 'docs generate' }), cta: 'Generate' },
  ]
  const setupDone = steps.every((s) => s.done)
  const testsTotal = h.tests ? h.tests.passing + h.tests.failing + h.tests.warning : 0
  const passRate = testsTotal ? Math.round((100 * h.tests!.passing) / testsTotal) : 0

  const viewed = p.environment && p.environment.kind !== 'development' ? p.environment.name : 'your workspace'
  const first = h.built ? h.problems.first : null
  const healthy = h.built ? h.models.filter((m) => m.state === 'healthy').length : 0
  const [title, detail] = !h.built ? [p.name, `Nothing is built in ${viewed} yet.`]
    : first ? [
      `${NUMBER[h.problems.count] ?? h.problems.count} ${h.problems.count === 1 ? KIND[first.resource_type] ?? 'thing' : 'things'} to fix`,
      `${healthy ? `${plural(healthy, 'model is', 'models are')} healthy` : 'No model is healthy'} in ${viewed}.`]
    : healthy && healthy === h.models.length ? ['Everything is healthy', `Nothing is failing in ${viewed}.`]
    : healthy ? ['Nothing is failing', `${healthy} of ${h.models.length} models are healthy in ${viewed}.`]
    : ['Nothing is failing', `No model has been checked in ${viewed} yet.`]
  // an environment's own work is its jobs; your workspace's is the commands you ran
  const jobView = h.job_runs?.length > 0
  const late = h.loads?.pipelines.filter((x) => x.status === 'stale' || x.status === 'failing') ?? []

  return (
    <>
      <div className="page-head home-head">
        <div>
          <h1>{title}</h1>
          <p className="lead">{detail}</p>
          <div className="sub row">
            <span>{p.name}</span><span>·</span>
            <span><Icon name="database" size={13} /> {p.artifacts.adapter_type ?? (conns && !conns.connections.length ? 'no warehouse yet' : 'not built yet')}</span>
            {p.git?.dirty && <span className="badge b-warn">uncommitted changes</span>}
          </div>
        </div>
        {can('developer') && !p?.read_only && (
          <ActionBar>
            <button onClick={() => navigate(`/p/${projectId}/develop`)}><Icon name="code" /> Open editor</button>
            <button className="primary" onClick={() => start({ command: 'build', refresh_catalog: true })}><Icon name="play" /> Build</button>
          </ActionBar>
        )}
      </div>

      {!setupDone && can('developer') && !p?.read_only && (
        <div className="panel" style={{ marginBottom: 16 }}>
          <h2>Get started</h2>
          <div className="steps">
            {steps.map((s, i) => (
              <div key={s.label} className={`step ${s.done ? 'done' : ''}`}>
                <div className="n">{s.done ? '✓' : i + 1}</div>
                <div className="grow"><b>{s.label}</b><div className="sub" style={{ fontSize: 12.5 }}>{s.detail}</div></div>
                {!s.done && <button onClick={s.action}>{s.cta}</button>}
              </div>
            ))}
          </div>
        </div>
      )}

      <ErrorBox error={runError} />
      {runId && (
        <div className="panel" style={{ marginBottom: 16 }}>
          <RunConsole runId={runId} projectId={projectId!} onDone={() => { reload(); reloadProject() }} />
        </div>
      )}

      {h.built ? (
        <>
          <div className={'home-grid' + (h.loads ? '' : ' no-loads')}>
            <ModelMap models={h.models} projectId={projectId!} />
            {first ? (
              <section className="panel home-fix">
                <h2>{first.name} is failing</h2>
                <p>{first.reason}</p>
                {first.affects > 0 && <p>{plural(first.affects, 'thing reads', 'things read')} from it.</p>}
                <div className="actions">
                  <Link className="button" to={`/p/${projectId}/catalog/${encodeURIComponent(first.unique_id)}`}>See what failed</Link>
                  {h.problems.count > 1 && <Link className="more" to={`/p/${projectId}/monitor`}>All {h.problems.count} issues</Link>}
                </div>
              </section>
            ) : (
              <section className="panel home-ok">
                <h2>Tests</h2>
                <div className="big">{testsTotal ? `${passRate}%` : '–'}</div>
                <p>{testsTotal ? `${h.tests!.passing} of ${testsTotal} passed on their last run.` : 'No test has run yet.'}
                  {h.tests!.warning ? ` ${plural(h.tests!.warning, 'warning')}.` : ''}</p>
              </section>
            )}
            {h.loads && (
              <section className="panel home-loads">
                <h2>Rows loaded, last 24 hours</h2>
                <div className="big">{h.loads.rows.toLocaleString()}</div>
                <p>{late.length ? `${late[0].name} ${late[0].status === 'failing' ? 'failed its last load' : 'is late'}${late.length > 1 ? `, and ${late.length - 1} more` : ''}. `
                  : h.loads.pipelines.every((x) => x.status === 'never') ? 'No pipeline has loaded yet. ' : 'Every load is on time. '}
                  <Link to={`/p/${projectId}/ingest`}>{plural(h.loads.pipelines.length, 'pipeline')}</Link></p>
              </section>
            )}
            <section className="panel home-runs">
              <div className="spread"><h2>{jobView ? 'Latest job runs' : 'Recent runs'}</h2><Link to={`/p/${projectId}/jobs?tab=history`}>All runs</Link></div>
              {jobView ? h.job_runs.map((r) => (
                <Link key={r.id} className="run" to={`/p/${projectId}/jobs/runs/${r.id}`}>
                  <span className="what">{r.job_name}</span><Status value={r.status} />
                  <span className="when">{fmtTime(r.started_at ?? r.queued_at)}</span><span className="took">{fmtSecs(r.elapsed)}</span>
                </Link>
              )) : h.last_runs.map((r) => (
                <Link key={r.id} className="run" to={`/p/${projectId}/runs/${r.id}`} title={r.command}>
                  <span className="what mono">{r.command}</span>
                  {r.failed ? <span className="badge b-bad">{r.failed} failed</span> : <Status value={r.status} />}
                  <span className="when">{fmtTime(r.started_at)}</span><span className="took">{fmtSecs(r.elapsed)}</span>
                </Link>
              ))}
              {!jobView && !h.last_runs.length && <p className="sub">No runs yet.</p>}
            </section>
          </div>

          <div className="home-low">
            <section className="panel">
              <h2>Coverage</h2>
              <Coverage label="Models with a description" value={h.coverage!.models_documented_pct} />
              <Coverage label="Columns with a description" value={h.coverage!.columns_documented_pct} />
              <Coverage label="Models with a test" value={h.coverage!.models_tested_pct} />
            </section>
            <section className="panel">
              <h2>In this project</h2>
              <dl className="tally">
                {Object.entries(h.counts!).filter(([k]) => k !== 'models').map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v.toLocaleString()}</dd></div>)}
                <div><dt>contracts</dt><dd>{h.coverage!.contracts}</dd></div>
              </dl>
            </section>
            {can('developer') && !p.read_only && (
              <section className="panel">
                <h2>Run in your workspace</h2>
                <div className="actions">
                  {QUICK.map((q) => <button key={q.label} title={q.hint} onClick={() => start(q.body)}><Icon name={q.icon} size={14} /> {q.label}</button>)}
                </div>
              </section>
            )}
          </div>
        </>
      ) : (
        <div className="panel empty-state">
          <h2>No build yet</h2>
          <p className="sub">{!can('developer') || p.read_only ? 'Models, lineage and health show here once it is built.'
            : conns?.connections.length ? 'Build the project to see models, lineage and health here.'
            : 'Connect a warehouse and build the project to see models, lineage and health here.'}</p>
        </div>
      )}

    </>
  )
}
