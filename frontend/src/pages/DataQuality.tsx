import { Fragment, useEffect, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { Spark, type Profile } from '../components/profile'
import { Empty, ErrorBox, NeedsArtifacts, Status, fmtTime, useApi, Pending, Loading } from '../components/common'
import { useSession } from '../components/auth'

type Grade = 'A' | 'B' | 'C' | 'D' | 'F'
const GRADE: Record<Grade, string> = { A: 'b-ok', B: 'b-ok', C: 'b-warn', D: 'b-bad', F: 'b-bad' }
interface Card { unique_id: string; name: string; domain: string; score: number; grade: Grade; tests: number; failing: number; issues: string[]; profiled_at: string | null; parts: Record<'tests' | 'coverage' | 'monitors' | 'profile', number> }
interface Scores {
  built: boolean; score: number; grade: Grade; profiled: number; environment: string; models: Card[]
  domains: { domain: string; models: number; score: number; grade: Grade; failing_tests: number; worst: string[] }[]
  history: { day: string; score: number }[]; weights: Record<string, number>
}
const MAX = { tests: 40, coverage: 25, monitors: 15, profile: 20 }
const link = (pid: string, uid: string) => `/p/${pid}/catalog/${encodeURIComponent(uid)}`

export default function DataQuality() {
  const { projectId = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const tab = (['scores', 'targets', 'tests', 'profiling'] as const).find((t) => t === params.get('tab')) ?? 'scores'
  const setTab = (t: string) => setParams(t === 'scores' ? {} : { tab: t })
  return (
    <>
      <div className="page-head">
        <div><h1>Data quality</h1><div className="sub">Scores, failing tests with the rows behind them, and profiling of your tables. Tests run in dbt, anomaly monitors in Elementary.</div></div>
      </div>
      <div className="tabs">
        <button className={tab === 'scores' ? 'on' : ''} onClick={() => setTab('scores')}>Scores</button>
        <button className={tab === 'targets' ? 'on' : ''} onClick={() => setTab('targets')}>Targets</button>
        <button className={tab === 'tests' ? 'on' : ''} onClick={() => setTab('tests')}>Tests and failures</button>
        <button className={tab === 'profiling' ? 'on' : ''} onClick={() => setTab('profiling')}>Profiling</button>
      </div>
      {tab === 'scores' && <ScoresTab projectId={projectId} />}
      {tab === 'targets' && <TargetsTab projectId={projectId} />}
      {tab === 'tests' && <TestsTab projectId={projectId} />}
      {tab === 'profiling' && <ProfilingTab projectId={projectId} />}
    </>
  )
}

function ScoresTab({ projectId }: { projectId: string }) {
  const { data, error } = useApi<Scores>(`/api/projects/${projectId}/dataquality/scores`)
  const [domain, setDomain] = useState('')
  const [open, setOpen] = useState<string | null>(null)
  if (!data) return <Pending error={error} />
  if (!data.built) return <NeedsArtifacts projectId={Number(projectId)} />
  const rows = data.models.filter((m) => !domain || m.domain === domain)
  return (
    <div className="stack">
      <div className="grid" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))' }}>
        <div className="stat"><div className="hint">Project score</div><div className="v"><b>{data.score}</b> <span className={'badge ' + GRADE[data.grade]}>{data.grade}</span></div></div>
        <div className="stat"><div className="hint">Models profiled</div><div className="v"><b>{data.profiled}</b> / {data.models.length}</div></div>
        <div className="stat"><div className="hint">Failing tests</div><div className="v"><b>{data.models.reduce((s, m) => s + m.failing, 0)}</b></div></div>
        <div className="stat"><div className="hint">Trend, last 90 days</div><Spark values={data.history.map((h) => h.score)} /></div>
      </div>
      <div className="hint">Score: {Object.entries(data.weights).map(([k, v]) => `${k} ${v}`).join(' · ')}. Viewing {data.environment}.</div>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Domain</th><th>Score</th><th>Models</th><th>Failing tests</th><th>Weakest</th></tr></thead>
          <tbody>
            {data.domains.map((d) => (
              <tr key={d.domain} onClick={() => setDomain(domain === d.domain ? '' : d.domain)} style={{ cursor: 'pointer', fontWeight: domain === d.domain ? 600 : 400 }}>
                <td>{d.domain}</td><td><span className={'badge ' + GRADE[d.grade]}>{d.grade}</span> {d.score}</td><td>{d.models}</td><td>{d.failing_tests || '–'}</td><td className="hint">{d.worst.join(', ')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Model {domain && <span className="badge" onClick={() => setDomain('')} style={{ cursor: 'pointer' }}>{domain} ×</span>}</th><th>Score</th>{(Object.keys(MAX) as (keyof typeof MAX)[]).map((k) => <th key={k}>{k}</th>)}</tr></thead>
          <tbody>
            {rows.map((m) => (
              <Fragment key={m.unique_id}>
                <tr onClick={() => setOpen(open === m.unique_id ? null : m.unique_id)} style={{ cursor: 'pointer' }}>
                  <td><Link to={link(projectId, m.unique_id)} onClick={(e) => e.stopPropagation()}><b>{m.name}</b></Link><div className="hint">{m.domain}</div></td>
                  <td><span className={'badge ' + GRADE[m.grade]}>{m.grade}</span> {m.score}</td>
                  {(Object.keys(MAX) as (keyof typeof MAX)[]).map((k) => <td key={k}><span className="meter" title={`${m.parts[k]} of ${MAX[k]}`}><span style={{ width: `${(100 * m.parts[k]) / MAX[k]}%` }} /></span></td>)}
                </tr>
                {open === m.unique_id && (
                  <tr><td colSpan={6} style={{ background: 'var(--bg)' }}>
                    {m.issues.length ? m.issues.map((i) => <div key={i}>• {i}</div>) : 'Nothing to fix.'}
                    <div className="hint" style={{ marginTop: 4 }}>{m.tests} tests · {m.profiled_at ? `profiled ${fmtTime(m.profiled_at)}` : 'never profiled'} · <Link to={link(projectId, m.unique_id)}>open the model to profile it and add tests</Link></div>
                  </td></tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
        {!rows.length && <Empty>No models.</Empty>}
      </div>
    </div>
  )
}

interface TestRow { unique_id: string; name: string; test: string; namespace: string | null; column: string | null; model: string; model_unique_id: string; status: string | null; at: string | null; severity: string | null }
interface Failing { masked?: string[]; test: string; kind: string; source: string; total: number | null; columns: string[]; rows: unknown[][]; truncated: boolean; sql: string; kwargs: Record<string, unknown> }

function TestsTab({ projectId }: { projectId: string }) {
  const { data, error } = useApi<{ built: boolean; tests: TestRow[] }>(`/api/projects/${projectId}/dataquality/tests`)
  const [only, setOnly] = useState(true)
  const [sel, setSel] = useState<TestRow | null>(null)
  const [out, setOut] = useState<Failing | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  if (!data) return <Pending error={error} />
  if (!data.built) return <NeedsArtifacts projectId={Number(projectId)} />
  const show = async (t: TestRow) => {
    setSel(t); setOut(null); setErr(null); setBusy(true)
    try { setOut(await api.post(`/api/projects/${projectId}/dataquality/failing-rows`, { test_uid: t.unique_id, limit: 50 })) } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  const rows = data.tests.filter((t) => !only || ['fail', 'error', 'warn'].includes(t.status ?? ''))
  return (
    <div className="stack">
      <label className="row"><input type="checkbox" checked={only} onChange={(e) => setOnly(e.target.checked)} /> Only failing and warning tests <span className="hint">({data.tests.length} tests in total)</span></label>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Test</th><th>Model</th><th>Column</th><th>Result</th><th>Last run</th><th></th></tr></thead>
          <tbody>
            {rows.map((t) => (
              <tr key={t.unique_id}>
                <td className="mono">{t.namespace ? `${t.namespace}.` : ''}{t.test}</td>
                <td><Link to={link(projectId, t.model_unique_id)}>{t.model}</Link></td>
                <td className="mono">{t.column ?? '–'}</td>
                <td><Status value={t.status} /></td>
                <td className="hint">{fmtTime(t.at)}</td>
                <td><button onClick={() => show(t)}>Failing rows</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && <Empty>{only ? 'No failing tests.' : 'No tests in this project yet.'}</Empty>}
      </div>
      {sel && (
        <div className="panel">
          <div className="spread"><h2>{sel.name}</h2><button onClick={() => { setSel(null); setOut(null) }}>Close</button></div>
          {busy && <div className="hint">Running the test's query read-only…</div>}
          <ErrorBox error={err} />
          {out && (
            <>
              <div className="hint">{out.total == null ? 'More than the rows shown' : `${out.total.toLocaleString()} failing row${out.total === 1 ? '' : 's'}`} · from the {out.source}{out.truncated ? ' · showing the first rows' : ''}. This view is recorded in the audit log.</div>
              {!!out.masked?.length && <div className="notice">Hidden for you (sensitive): {out.masked.join(', ')}.</div>}
              {out.rows.length ? (
                <div className="table-wrap" style={{ maxHeight: 360, overflow: 'auto' }}>
                  <table><thead><tr>{out.columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
                    <tbody>{out.rows.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j} className="mono" style={{ fontSize: 12 }}>{v == null ? <span className="hint">null</span> : String(v)}</td>)}</tr>)}</tbody></table>
                </div>
              ) : <div className="notice">No rows fail right now. The failure may have been fixed since the last run.</div>}
              <details><summary className="hint">SQL</summary><pre className="code">{out.sql}</pre></details>
            </>
          )}
        </div>
      )}
    </div>
  )
}

interface Overview {
  environment: string
  environment_id: number | null
  next_run: string | null
  scheduled_count: number
  nodes: { unique_id: string; name: string; type: string; materialized: string; table: TableSched; profile: { id: number; at: string; rows: number | null; sampled: boolean; columns: number; flags: number; mode: string; new_rows: number | null; watermark: string | null } | null }[]
  settings: { enabled: boolean; schedule: string; sample_rows: number; max_columns: number; max_models: number; include_views: boolean; include_sources: boolean; incremental: boolean; full_every_days: number; all_tables: boolean }
  batch: { state: string; total: number; done: number; failed: { unique_id: string; error: string }[]; current: string | null; incremental?: number; unchanged?: number; full?: number } | null
}

interface TableSched { scheduled: boolean; explicit: boolean; schedule: string | null; sample_rows: number | null; next_run: string | null }

/** One table's place on the schedule: on or off, its own cron and sample size (empty = the environment's). */
function TableCells({ base, uid, t, envCron, envSample, onSaved, onError }: { base: string; uid: string; t: TableSched; envCron: string; envSample: number; onSaved: (scheduled?: boolean) => void; onError: (m: string) => void }) {
  const [cron, setCron] = useState(t.schedule ?? '')
  const [sample, setSample] = useState(t.sample_rows == null ? '' : String(t.sample_rows))
  useEffect(() => { setCron(t.schedule ?? ''); setSample(t.sample_rows == null ? '' : String(t.sample_rows)) }, [t.schedule, t.sample_rows])
  const put = async (change: Record<string, unknown>) => {
    try { await api.put(`${base}/settings`, { tables: { [uid]: change } }); onSaved(change.scheduled === true) } catch (e) { onError((e as Error).message) }
  }
  return (
    <>
      <td><label className="row" title={t.next_run ? `Next run ${fmtTime(t.next_run)}` : undefined}><input type="checkbox" aria-label="Profile on the schedule" checked={t.scheduled} onChange={(e) => put({ scheduled: e.target.checked })} />{t.scheduled && t.next_run && <span className="hint">{fmtTime(t.next_run)}</span>}</label></td>
      <td><input className="mono" aria-label="Own schedule (cron)" placeholder={envCron} value={cron} disabled={!t.scheduled} onChange={(e) => setCron(e.target.value)} onBlur={() => cron !== (t.schedule ?? '') && put({ schedule: cron })} style={{ width: 110 }} /></td>
      <td><input type="number" aria-label="Sample above rows" placeholder={envSample.toLocaleString()} value={sample} onChange={(e) => setSample(e.target.value)} onBlur={() => sample !== (t.sample_rows == null ? '' : String(t.sample_rows)) && put({ sample_rows: sample === '' ? null : Number(sample) })} style={{ width: 100 }} /></td>
    </>
  )
}

const modeBadge = (p: { mode: string; new_rows: number | null }) =>
  p.mode === 'incremental' ? <span className="badge b-info" title="Only rows added since the last profile were read">+{(p.new_rows ?? 0).toLocaleString()} new</span>
    : p.mode === 'unchanged' ? <span className="badge" title="No new rows since the last profile, so nothing was read">no new rows</span>
      : <span className="badge" title="Every row (or a sample of a big table) was read">full</span>

function ProfilingTab({ projectId }: { projectId: string }) {
  const base = `/api/projects/${projectId}/profiling`
  const { data, error, reload } = useApi<Overview>(base)
  const [err, setErr] = useState<string | null>(null)
  const [form, setForm] = useState<Overview['settings'] | null>(null)
  const [formEnv, setFormEnv] = useState<number | null | undefined>(undefined)
  const [saved, setSaved] = useState(false)
  const running = data?.batch?.state === 'running'
  useEffect(() => {
    if (!running) return
    const t = setInterval(reload, 2000)
    return () => clearInterval(t)
  }, [running, reload])
  // each environment has its own settings: reload the form when the environment picker changes
  useEffect(() => { if (data && (!form || formEnv !== data.environment_id)) { setForm(data.settings); setFormEnv(data.environment_id); setSaved(false) } }, [data, form, formEnv])
  if (!data || !form) return <Pending error={error} />
  const start = async (body: object) => {
    setErr(null)
    try { await api.post(`${base}/run`, body); reload() } catch (e) { setErr((e as Error).message) }
  }
  const save = async () => {
    setErr(null); setSaved(false)
    try { await api.put(`${base}/settings`, form); setSaved(true); reload() } catch (e) { setErr((e as Error).message) }
  }
  const num = (k: 'sample_rows' | 'max_columns' | 'max_models' | 'full_every_days', width = 110) => (
    <input type="number" value={form[k]} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} style={{ width }} />
  )
  const b = data.batch
  const split = b && !running ? [b.incremental ? `${b.incremental} new rows only` : '', b.unchanged ? `${b.unchanged} unchanged` : '', b.full ? `${b.full} in full` : ''].filter(Boolean).join(', ') : ''
  return (
    <div className="stack">
      <ErrorBox error={err} />
      <div className="panel">
        <div className="spread">
          <h2>Schedule for {data.environment}</h2>
          <button onClick={save}>Save</button>
        </div>
        <div className="row" style={{ flexWrap: 'wrap', gap: 14 }}>
          <label className="row"><input type="checkbox" checked={form.enabled} onChange={(e) => setForm({ ...form, enabled: e.target.checked })} /> Profile on a schedule</label>
          <label className="row" title="Off: only the tables ticked under On schedule below. On: every table, minus the ones you untick."><input type="checkbox" checked={form.all_tables} onChange={(e) => setForm({ ...form, all_tables: e.target.checked })} /> Every table</label>
          <label>Default cron (UTC) <input value={form.schedule} onChange={(e) => setForm({ ...form, schedule: e.target.value })} className="mono" style={{ width: 130 }} /></label>
          <label>Default sample above {num('sample_rows')} rows</label>
          <label>Columns per table {num('max_columns')}</label>
          <label>Tables per run {num('max_models')}</label>
          <label className="row"><input type="checkbox" checked={form.include_views} onChange={(e) => setForm({ ...form, include_views: e.target.checked })} /> Views</label>
          <label className="row"><input type="checkbox" checked={form.include_sources} onChange={(e) => setForm({ ...form, include_sources: e.target.checked })} /> Sources</label>
        </div>
        <div className="row" style={{ flexWrap: 'wrap', gap: 14, marginTop: 8 }}>
          <label className="row"><input type="checkbox" checked={form.incremental} onChange={(e) => setForm({ ...form, incremental: e.target.checked })} /> Profile only new rows after the first profile</label>
          <label>Full profile every {num('full_every_days', 70)} days (0 = never)</label>
        </div>
        <div className="hint">
          Each environment has its own schedule; switch the environment picker to set another one. {data.scheduled_count} table{data.scheduled_count === 1 ? '' : 's'} on the schedule: tick them under On schedule below, and give a table its own cron or sample size there (empty uses the defaults). Due tables are profiled one after another, never all at once.
          {' '}New rows are found with a column that says when a row arrived: dlt's _dlt_load_id, a source's loaded_at_field, or an incremental model's filter column. Models rebuilt on every run are profiled in full unless you pick a column on their profile.
          {' '}When rows were updated or deleted, or columns changed, Eltmo profiles in full again. Jobs can profile what they built: tick "Profile what this job built" on the job.
          {' '}Big tables are read through TABLESAMPLE (a random() filter on Redshift); rates and distinct counts of a sampled table are estimates. {saved && 'Saved.'}
        </div>
      </div>
      <div className="spread">
        <div className="hint">Viewing {data.environment}. {b && (running ? `Profiling ${b.done} of ${b.total}…` : `Last run: ${b.done} of ${b.total} done${split ? ` (${split})` : ''}${b.failed.length ? `, ${b.failed.length} failed` : ''}.`)}</div>
        <div className="row">
          <button disabled={running} onClick={() => start({ all: true, full: true })} title="Read every row again, even where only new rows would be read">Full re-profile</button>
          <button className="primary" disabled={running} onClick={() => start({ all: true })}>Profile everything now</button>
        </div>
      </div>
      {data.batch?.failed.map((f) => <div key={f.unique_id} className="notice error"><span className="mono">{f.unique_id}</span>: {f.error}</div>)}
      <div className="table-wrap">
        <table>
          <thead><tr><th>Table</th><th>Type</th><th>Rows</th><th>Columns</th><th>Flags</th><th>Profiled</th><th>Last run read</th><th>On schedule</th><th>Own cron</th><th>Sample above</th><th></th></tr></thead>
          <tbody>
            {data.nodes.map((n) => (
              <tr key={n.unique_id}>
                <td><Link to={link(projectId, n.unique_id)}><b>{n.name}</b></Link></td>
                <td><span className="badge">{n.materialized}</span></td>
                <td>{n.profile ? <>{n.profile.rows?.toLocaleString()}{n.profile.sampled && <span className="badge b-warn" style={{ marginLeft: 4 }}>sample</span>}</> : '–'}</td>
                <td>{n.profile?.columns ?? '–'}</td>
                <td>{n.profile?.flags ? <span className="badge b-info">{n.profile.flags}</span> : '–'}</td>
                <td className="hint">{n.profile ? fmtTime(n.profile.at) : 'never'}</td>
                <td>{n.profile ? modeBadge(n.profile) : '–'}</td>
                <TableCells base={base} uid={n.unique_id} t={n.table} envCron={data.settings.schedule} envSample={data.settings.sample_rows} onSaved={(on) => { if (on) setForm((f) => f && { ...f, enabled: true }); reload() }} onError={setErr} />
                <td><button disabled={running} onClick={() => start({ uids: [n.unique_id] })}>Profile</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!data.nodes.length && <Empty>No tables yet. Build the project first.</Empty>}
      </div>
    </div>
  )
}

export type { Profile }


interface Objective { key: string; label: string; unit: string; target: number; actual: number | null; met: boolean | null; higher_is_better: boolean; detail: string }
interface TargetCard {
  name: string; title: string; owner: string | null; critical: boolean; select: Record<string, string | string[]>; product?: string | null
  objectives: Objective[]; models: number; status: 'met' | 'missed' | 'unknown'; compliance_pct: number | null
  history: { day: string; status: string }[]
}
interface RawTarget { name: string; title?: string; owner?: string; critical?: boolean; select: Record<string, string | string[]>; objectives: Record<string, number> }
interface TargetsInfo {
  built: boolean; environment: string; targets: TargetCard[]; counts: { met: number; missed: number; unknown: number }
  raw: RawTarget[]; product_problems: string[]; objectives: Record<string, { label: string; unit: string; higher_is_better: boolean }>; selectors: string[]; file: string
}
const T_BADGE = { met: 'b-ok', missed: 'b-bad', unknown: '' }
const T_LABEL = { met: 'Met', missed: 'Missed', unknown: 'Not enough data' }
const selText = (s: Record<string, string | string[]>) => Object.entries(s).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(', ') : v}`).join(' · ')

/** Scorecard per quality target (what good enough means for a group of models), and the editor for them. */
function TargetsTab({ projectId }: { projectId: string }) {
  const { can } = useSession()
  const { data, error, reload } = useApi<TargetsInfo>(`/api/projects/${projectId}/quality-targets`)
  const [editing, setEditing] = useState(false)
  if (error) return <ErrorBox error={error} />
  if (!data) return <Loading />
  if (!data.built) return <NeedsArtifacts projectId={Number(projectId)} />
  return (
    <>
      <p className="sub">What good enough means for a group of models, and whether they meet it in {data.environment}. Targets live in <span className="mono">{data.file}</span> and go through a pull request like the models. A missed target shows on the <Link to={`/p/${projectId}/monitor`}>Issues</Link> page; mark it <b>critical</b> to page on-call.</p>
      {data.product_problems.map((m) => <div key={m} className="notice">Product target ignored: {m}</div>)}
      {data.targets.length > 0 && (
        <div className="grid g4" style={{ marginBottom: 16 }}>
          <div className="panel stat"><div className="v"><span className="dot ok" /> {data.counts.met}</div><div className="l">Met</div></div>
          <div className="panel stat"><div className="v"><span className="dot bad" /> {data.counts.missed}</div><div className="l">Missed</div></div>
          <div className="panel stat"><div className="v">{data.counts.unknown}</div><div className="l">Not enough data yet</div></div>
        </div>
      )}
      {can('developer') && !editing && <p><button onClick={() => setEditing(true)}>{data.raw.length ? 'Edit targets' : 'Add a target'}</button></p>}
      {editing && <TargetsEditor projectId={projectId} info={data} onDone={() => { setEditing(false); reload() }} />}
      {data.targets.length === 0 && !editing && <Empty>No quality targets yet. A target says, for example, that every model in the finance domain must pass all its tests and have been built in the last 24 hours.</Empty>}
      <div className="grid g2">
        {data.targets.map((t) => (
          <div className="panel" key={t.name}>
            <div className="row" style={{ justifyContent: 'space-between' }}>
              <h3 style={{ margin: 0 }}>{t.title} {t.critical && <span className="badge b-warn" title="A miss pages on-call">critical</span>}</h3>
              <span className={`badge ${T_BADGE[t.status]}`}>{T_LABEL[t.status]}</span>
            </div>
            <div className="sub">{t.models} model{t.models === 1 ? '' : 's'} · {t.product ? <>data product <Link to={`/p/${projectId}/products/${encodeURIComponent(t.product)}`}>{t.product}</Link> (edit its targets in the product)</> : selText(t.select)}{t.owner ? ` · owner ${t.owner}` : ''}</div>
            <table style={{ marginTop: 8 }}>
              <tbody>
                {t.objectives.map((o) => (
                  <tr key={o.key}>
                    <td><span className={o.met == null ? 'dot' : o.met ? 'dot ok' : 'dot bad'} /> {o.label}</td>
                    <td>{o.actual == null ? <span className="sub">no data</span> : <b>{o.actual}{o.unit}</b>}</td>
                    <td className="sub">{o.higher_is_better ? 'at least' : 'at most'} {o.target}{o.unit}</td>
                    <td className="sub">{o.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="sub" style={{ marginTop: 6 }}>
              {t.compliance_pct == null ? 'No history yet' : `Met on ${t.compliance_pct}% of the last ${t.history.filter((h) => h.status !== 'unknown').length} days`}
              {t.history.length > 0 && <span style={{ marginLeft: 8 }}>{t.history.slice(-30).map((h) => <span key={h.day} title={`${h.day}: ${h.status}`} className={h.status === 'met' ? 'dot ok' : h.status === 'missed' ? 'dot bad' : 'dot'} style={{ marginRight: 2 }} />)}</span>}
            </div>
          </div>
        ))}
      </div>
    </>
  )
}

function TargetsEditor({ projectId, info, onDone }: { projectId: string; info: TargetsInfo; onDone: () => void }) {
  const [items, setItems] = useState<RawTarget[]>(() => info.raw.map((t) => ({ ...t, objectives: { ...t.objectives }, select: { ...t.select } })))
  const [err, setErr] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)
  const patch = (i: number, p: Partial<RawTarget>) => setItems(items.map((t, n) => (n === i ? { ...t, ...p } : t)))
  const csvOf = (v: string | string[] | undefined) => (Array.isArray(v) ? v.join(', ') : v ?? '')
  const save = async () => {
    setErr(null)
    const clean = items.map((t) => ({
      ...t, name: t.name.trim(),
      select: Object.fromEntries(Object.entries(t.select).map(([k, v]) => [k, typeof v === 'string' && v.includes(',') ? v.split(',').map((x) => x.trim()).filter(Boolean) : v]).filter(([, v]) => v !== '')),
      objectives: Object.fromEntries(Object.entries(t.objectives).filter(([, v]) => v !== null && (v as unknown) !== '')),
    }))
    try { await api.put(`/api/projects/${projectId}/quality-targets`, { targets: clean }); setSaved(true) } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <ErrorBox error={err} />
      {saved && <div className="notice">Saved to <span className="mono">{info.file}</span> in your workspace. Commit it from the <Link to={`/p/${projectId}/git`}>Git page</Link> to share it. <button onClick={onDone}>Done</button></div>}
      {items.map((t, i) => (
        <div key={i} className="panel" style={{ marginBottom: 10 }}>
          <div className="row">
            <div className="field" style={{ flex: 1 }}><label>Id</label><input value={t.name} onChange={(e) => patch(i, { name: e.target.value })} placeholder="finance-marts" /></div>
            <div className="field" style={{ flex: 2 }}><label>Title</label><input value={t.title ?? ''} onChange={(e) => patch(i, { title: e.target.value })} placeholder="Finance marts" /></div>
            <div className="field" style={{ flex: 1 }}><label>Owner</label><input value={t.owner ?? ''} onChange={(e) => patch(i, { owner: e.target.value })} /></div>
            <label className="row" style={{ gap: 4, alignSelf: 'flex-end' }}><input type="checkbox" checked={!!t.critical} onChange={(e) => patch(i, { critical: e.target.checked })} /> Critical</label>
            <button style={{ alignSelf: 'flex-end' }} onClick={() => setItems(items.filter((_, n) => n !== i))}>Remove</button>
          </div>
          <div className="row" style={{ flexWrap: 'wrap' }}>
            {info.selectors.map((k) => (
              <div className="field" key={k} style={{ flex: '1 1 160px' }}>
                <label>{k === 'models' ? 'Models (names)' : `Select by ${k}`}</label>
                <input value={csvOf(t.select[k])} onChange={(e) => patch(i, { select: { ...t.select, [k]: e.target.value } })} placeholder={k === 'models' ? 'stg_orders, orders' : ''} />
              </div>
            ))}
          </div>
          <div className="row" style={{ flexWrap: 'wrap' }}>
            {Object.entries(info.objectives).map(([k, o]) => (
              <div className="field" key={k} style={{ flex: '1 1 150px' }}>
                <label>{o.label} {o.higher_is_better ? '≥' : '≤'}{o.unit}</label>
                <input type="number" value={t.objectives[k] ?? ''} onChange={(e) => patch(i, { objectives: { ...t.objectives, [k]: e.target.value === '' ? ('' as unknown as number) : Number(e.target.value) } })} />
              </div>
            ))}
          </div>
        </div>
      ))}
      <div className="row" style={{ gap: 8 }}>
        <button onClick={() => setItems([...items, { name: '', select: {}, objectives: { max_failing_tests: 0 } }])}>Add target</button>
        <button className="primary" onClick={save}>Save to workspace</button>
        <button onClick={onDone}>Close</button>
      </div>
    </div>
  )
}
