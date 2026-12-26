import { useEffect, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api'
import { Empty, ErrorBox, Status, fmtSecs, fmtTime, shortId, useApi, Pending } from '../components/common'

interface Stats {
  totals: { runs: number; succeeded: number; failed: number; avg_elapsed: number | null; last_run_at: string | null }
  daily: { day: string; runs: number; succeeded: number; failed: number; avg_elapsed: number }[]
  slowest: { unique_id: string; resource_type: string; avg_time: number; max_time: number; executions: number }[]
  failing: { unique_id: string; resource_type: string; failures: number; last_failure: string; last_message: string; fixed?: number }[]
}
interface ElementaryTest {
  test_unique_id: string; model_unique_id: string; table_name: string; column_name: string | null; test_type: string
  test_sub_type: string; test_short_name: string; test_name: string; status: string; severity: string; failures: number
  test_results_description: string | null; detected_at: string
}
interface Elem {
  installed: boolean
  error?: string
  schema?: string
  own_schema?: boolean
  setup?: { packages_yml: string; dbt_project_yml: string; commands: string; docs: string }
  test_counts?: Record<string, number>
  latest_tests?: ElementaryTest[]
  anomalies?: ElementaryTest[]
  daily_tests?: { day: string; passed: number; warned: number; failed: number }[]
  invocations?: { invocation_id: string; command: string; run_started_at: string; target_name: string; orchestrator: string | null; job_name: string | null }[]
  model_runs?: { unique_id: string; name: string; status: string; execution_time: number; generated_at: string; rows_affected: number | null }[]
}

function Bars({ data, keys }: { data: Record<string, number | string>[]; keys: [string, string][] }) {
  const max = Math.max(1, ...data.map((d) => keys.reduce((s, [k]) => s + Number(d[k] ?? 0), 0)))
  return (
    <div className="bars">
      {data.map((d, i) => (
        <div key={i} title={`${d.day}: ${keys.map(([k]) => `${k} ${d[k]}`).join(', ')}`} style={{ display: 'flex', flexDirection: 'column-reverse', height: '100%', background: 'none' }}>
          {keys.map(([k, color]) => <div key={k} style={{ height: `${(Number(d[k] ?? 0) / max) * 100}%`, background: color }} />)}
        </div>
      ))}
    </div>
  )
}

export default function Observability() {
  const { projectId } = useParams()
  const [tab, setTab] = useState<'app' | 'elementary'>('app')
  return (
    <>
      <div className="page-head">
        <div><h1>Observability</h1><div className="sub">Run health from the app, and data quality from Elementary in your warehouse.</div></div>
      </div>
      <div className="tabs">
        <button className={tab === 'app' ? 'on' : ''} onClick={() => setTab('app')}>Pipeline runs</button>
        <button className={tab === 'elementary' ? 'on' : ''} onClick={() => setTab('elementary')}>Data quality (Elementary)</button>
      </div>
      {tab === 'app' ? <AppStats projectId={projectId!} /> : <ElementaryView projectId={projectId!} />}
    </>
  )
}

/** An error message clamped to two lines; click to read all of it. */
function ExpandMsg({ text }: { text: string }) {
  const [open, setOpen] = useState(false)
  return <div className={`msg${open ? ' open' : ''}`} title={open ? 'Click to collapse' : 'Click to expand'} onClick={() => setOpen(!open)}>{text}</div>
}

function AppStats({ projectId }: { projectId: string }) {
  const { data: s, error: sErr } = useApi<Stats>(`/api/projects/${projectId}/observability`)
  if (!s) return <Pending error={sErr} />
  if (!s.totals.runs) return <Empty>No runs yet. Run a build from Develop to start collecting history.</Empty>
  const rate = s.totals.runs ? Math.round((100 * s.totals.succeeded) / s.totals.runs) : 0
  const link = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  return (
    <>
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{s.totals.runs}</div><div className="l">Runs</div></div>
        <div className="panel stat"><div className="v" style={{ color: rate < 90 ? 'var(--bad)' : 'var(--ok)' }}>{rate}%</div><div className="l">Success rate</div></div>
        <div className="panel stat"><div className="v">{fmtSecs(s.totals.avg_elapsed)}</div><div className="l">Average duration</div></div>
        <div className="panel stat"><div className="v">{fmtTime(s.totals.last_run_at)}</div><div className="l">Last run</div></div>
      </div>
      <div className="panel">
        <h3>Runs per day (last 30 days)</h3>
        <Bars data={s.daily} keys={[['succeeded', 'var(--ok)'], ['failed', 'var(--bad)']]} />
      </div>
      <div className="grid g2" style={{ marginTop: 16 }}>
        <div className="panel">
          <h2>Failing most often</h2>
          {s.failing.length ? (
            <ul className="rank-list">
              {s.failing.map((f) => (
                <li key={f.unique_id}>
                  <Link className="mono name" to={link(f.unique_id)} title={f.unique_id}>{shortId(f.unique_id)}</Link>
                  <span className="meta">{f.fixed ? <span className="badge b-ok">fixed since</span> : null} <span className={`badge ${f.fixed ? '' : 'b-bad'}`}>{f.failures}×</span> {fmtTime(f.last_failure)}</span>
                  {f.last_message && !f.fixed && <ExpandMsg text={f.last_message} />}
                </li>
              ))}
            </ul>
          ) : <p className="sub">No failures recorded.</p>}
        </div>
        <div className="panel">
          <h2>Slowest models</h2>
          <ul className="rank-list">
            {s.slowest.map((n) => (
              <li key={n.unique_id}>
                <Link className="mono name" to={link(n.unique_id)} title={n.unique_id}>{shortId(n.unique_id)}</Link>
                <span className="meta">{fmtSecs(n.avg_time)} avg · {fmtSecs(n.max_time)} max · {n.executions} runs</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </>
  )
}

function ElementaryView({ projectId }: { projectId: string }) {
  const { data: e, error, reload } = useApi<Elem>(`/api/projects/${projectId}/observability/elementary`)
  const [statusFilter, setStatusFilter] = useState('all')
  const [setup, setSetup] = useState<{ changed: string[]; steps: string[] } | null>(null)
  const [setupErr, setSetupErr] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  // while the setup runs in the background, look for the tables every 10 seconds
  useEffect(() => {
    if (!setup || e?.installed) return
    const t = setInterval(reload, 10000)
    return () => clearInterval(t)
  }, [setup, e?.installed, reload])
  const start = async () => {
    setStarting(true); setSetupErr(null)
    try { setSetup(await api.post(`/api/projects/${projectId}/observability/elementary/setup`, {})) } catch (x) { setSetupErr((x as Error).message) } finally { setStarting(false) }
  }
  if (error) return <ErrorBox error={error} />
  if (!e) return <p className="sub">Looking for Elementary tables in the warehouse…</p>
  if (!e.installed) {
    return (
      <div className="panel" style={{ maxWidth: 820 }}>
        <h2>Set up Elementary</h2>
        <div className="panel" style={{ background: 'var(--bg-soft, transparent)', marginBottom: 14 }}>
          <b>One click:</b> Eltmo adds Elementary to packages.yml and dbt_project.yml, then runs{' '}
          <code>dbt deps</code>, <code>dbt run --select elementary</code> and <code>dbt build</code> in your workspace.
          Quality and observability metrics appear here when the build finishes.
          <div style={{ marginTop: 10 }}>
            <button className="primary" disabled={starting || !!setup} onClick={start}>{setup ? 'Setting up…' : 'Set up Elementary'}</button>
          </div>
          {setupErr && <ErrorBox error={setupErr} />}
          {setup && (
            <p className="hint" style={{ marginTop: 8 }}>
              {setup.changed.length ? `Updated ${setup.changed.join(' and ')}. ` : 'Files were already configured. '}
              Running {setup.steps.join(', ')}; follow progress on the <Link to={`/p/${projectId}/jobs?tab=history`}>Run history</Link> page.
              Commit the changed files from Git so your team and CI get them too.
            </p>
          )}
        </div>
        <p className="sub">Or do it by hand:</p>
        {e.error && <ErrorBox error={`Could not query the warehouse: ${e.error}`} />}
        <p>
          The open-source Elementary dbt package records every run and test result in your warehouse, and adds anomaly
          detection tests (volume, freshness, schema changes, column metrics). Eltmo reads those tables, so runs from
          CI, Airflow or the terminal show up here too.
        </p>
        <h3>1. Add to packages.yml</h3>
        <pre className="code">{e.setup?.packages_yml}</pre>
        <h3 style={{ marginTop: 12 }}>2. Add to dbt_project.yml</h3>
        <pre className="code">{e.setup?.dbt_project_yml}</pre>
        <h3 style={{ marginTop: 12 }}>3. Install and build (from Develop)</h3>
        <pre className="code">{e.setup?.commands}</pre>
        <p className="hint">Docs: <a href={e.setup?.docs} target="_blank" rel="noreferrer">{e.setup?.docs}</a></p>
      </div>
    )
  }
  const tests = (e.latest_tests ?? []).filter((t) => statusFilter === 'all' || t.status === statusFilter)
  const link = (uid: string) => `/p/${projectId}/catalog/${encodeURIComponent(uid)}`
  return (
    <>
      {e.own_schema === false && (
        <div className="notice" style={{ marginBottom: 16 }}>
          Elementary's tables are in <b>{e.schema}</b>, mixed with your models. Move them into their own schema (<code>&lt;schema&gt;_elementary</code>)?
          {' '}<button disabled={starting || !!setup} onClick={start}>{setup ? 'Moving…' : 'Move to its own schema'}</button>
          {setupErr && <span className="error"> {setupErr}</span>}
          <div className="hint">Sets <code>+schema: elementary</code> in dbt_project.yml and rebuilds Elementary there. The old tables stay until you drop them.</div>
        </div>
      )}
      <div className="grid g4" style={{ marginBottom: 16 }}>
        {(['pass', 'warn', 'fail', 'error'] as const).map((k) => (
          <div key={k} className="panel stat" style={{ cursor: 'pointer' }} onClick={() => setStatusFilter(statusFilter === k ? 'all' : k)}>
            <div className="v" style={{ color: k === 'pass' ? 'var(--ok)' : k === 'warn' ? 'var(--warn)' : 'var(--bad)' }}>{e.test_counts?.[k] ?? 0}</div>
            <div className="l">Tests {k === 'pass' ? 'passing' : k === 'warn' ? 'warning' : k === 'fail' ? 'failing' : 'erroring'} (latest result)</div>
          </div>
        ))}
      </div>
      <div className="grid g2">
        <div className="panel">
          <h3>Test results per day</h3>
          <Bars data={e.daily_tests ?? []} keys={[['passed', 'var(--ok)'], ['warned', 'var(--warn)'], ['failed', 'var(--bad)']]} />
        </div>
        <div className="panel">
          <h3>Anomalies and schema changes</h3>
          {e.anomalies?.length ? e.anomalies.slice(0, 6).map((a) => (
            <div key={a.test_unique_id + a.detected_at} style={{ marginBottom: 8 }}>
              <div className="row"><Status value={a.status} /><b>{a.table_name}{a.column_name ? `.${a.column_name}` : ''}</b><span className="sub">{a.test_short_name}</span><span className="sub" style={{ marginLeft: 'auto' }}>{fmtTime(a.detected_at)}</span></div>
              <div className="sub" style={{ fontSize: 12.5 }}>{a.test_results_description}</div>
            </div>
          )) : <p className="sub">No anomalies detected.</p>}
        </div>
      </div>
      <div className="panel">
        <div className="spread"><h2>Tests ({tests.length})</h2><span className="sub">schema {e.schema}</span></div>
        <div className="table-wrap" style={{ maxHeight: 460 }}>
          <table>
            <thead><tr><th>Test</th><th>Model</th><th>Column</th><th>Type</th><th>Status</th><th>Failures</th><th>Detected</th></tr></thead>
            <tbody>
              {tests.map((t) => (
                <tr key={t.test_unique_id}>
                  <td><b>{t.test_short_name}</b><div className="sub" style={{ fontSize: 12 }}>{t.test_results_description}</div></td>
                  <td>{t.model_unique_id ? <Link className="mono" to={link(t.model_unique_id)}>{t.table_name}</Link> : t.table_name}</td>
                  <td className="mono">{t.column_name ?? '–'}</td>
                  <td>{t.test_type}{t.test_sub_type && t.test_sub_type !== 'generic' ? ` · ${t.test_sub_type}` : ''}</td>
                  <td><Status value={t.status} /></td>
                  <td>{t.failures ?? 0}</td>
                  <td>{fmtTime(t.detected_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      <div className="grid g2" style={{ marginTop: 16 }}>
        <div className="panel">
          <h2>Recent invocations</h2>
          <table><tbody>
            {e.invocations?.slice(0, 10).map((i) => (
              <tr key={i.invocation_id}><td className="mono">{i.command}</td><td>{i.target_name}</td><td className="sub">{i.orchestrator ?? i.job_name ?? ''}</td><td>{fmtTime(i.run_started_at)}</td></tr>
            ))}
          </tbody></table>
        </div>
        <div className="panel">
          <h2>Recent model executions</h2>
          <table><tbody>
            {e.model_runs?.slice(0, 10).map((r, i) => (
              <tr key={i}><td><Link className="mono" to={link(r.unique_id)}>{r.name}</Link></td><td><Status value={r.status} /></td><td>{fmtSecs(r.execution_time)}</td><td className="sub">{fmtTime(r.generated_at)}</td></tr>
            ))}
          </tbody></table>
        </div>
      </div>
      <p className="hint">Want alerts and the Elementary HTML report? Run <code>edr monitor</code> / <code>edr report</code> from the Elementary CLI.</p>
    </>
  )
}
