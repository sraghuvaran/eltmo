import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type CIInfo, type CIRun, type CISettings, type Environment, type Job, type RunSummary } from '../api'
import { useSession } from '../components/auth'
import { ErrorBox, Empty, Status, fmtSecs, fmtTime, useApi, Pending, Loading } from '../components/common'
import Icon from '../components/Icon'
import { DataDiffView, ImpactView } from '../components/impact'
import { LintReport } from '../components/lint'
import { ActionBar } from '../components/ui'
import Combobox from '../components/Combobox'

const label = (r: CIRun) => (r.pr_number ? `#${r.pr_number}${r.title ? ' ' + r.title : ''}` : r.head_ref)
const live = (r?: CIRun | null) => !!r && (r.status === 'queued' || r.status === 'running')

function duration(r: CIRun) {
  if (!r.started_at || !r.finished_at) return ''
  return fmtSecs((new Date(r.finished_at).getTime() - new Date(r.started_at).getTime()) / 1000)
}

export default function CI() {
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}`
  const nav = useNavigate()
  const { can, canProject } = useSession()
  const { data, reload, error } = useApi<CIInfo>(`${base}/ci`)
  const [branch, setBranch] = useState('')
  const { data: gitBranches } = useApi<{ local: string[]; remote_only: string[] }>(`${base}/git/branches`)
  const [err, setErr] = useState<string | null>(null)
  const [editing, setEditing] = useState(false)

  useEffect(() => {
    if (!data?.runs.some(live)) return
    const t = setInterval(reload, 3000)
    return () => clearInterval(t)
  }, [data, reload])

  const start = async () => {
    setErr(null)
    const text = branch.trim()
    const pr = text.match(/^#?(\d+)$/)
    try {
      const run = await api.post<CIRun>(`${base}/ci/runs`, pr ? { pr_number: Number(pr[1]) } : { branch: text })
      nav(`/p/${projectId}/ci/${run.id}`)
    } catch (e) {
      setErr((e as Error).message)
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Pull request CI</h1>
          <div className="sub">
            Every pull request builds only what it changed, in a schema of its own, reading everything else from {data?.compare_env?.name ?? 'production'}.
            You see the impact downstream and how the data changes before you merge.
          </div>
        </div>
        {canProject('admin') && !editing && <ActionBar><button onClick={() => setEditing(true)}><Icon name="settings" size={14} /> Settings</button></ActionBar>}
      </div>
      <ErrorBox error={error || err} />
      {!data && !error && <Loading />}
      {data && editing && <SettingsForm projectId={projectId!} info={data} onDone={() => { setEditing(false); reload() }} />}

      {data && !editing && (
        <div className="grid g3" style={{ marginBottom: 16 }}>
          <div className="panel">
            <h3>Status</h3>
            <p style={{ margin: 0 }}>
              {data.settings.enabled ? <span className="badge b-ok">on for GitHub pull requests</span> : <span className="badge">manual runs only</span>}
            </p>
            <div className="hint">
              Compares with <b>{data.compare_env?.name ?? 'no environment'}</b>
              {data.compare_env && !data.has_state && ' (not deployed yet: run its job once so CI can build only what changed)'}
              {data.settings.target ? <> and builds with the <span className="mono">{data.settings.target}</span> connection</> : null}.
            </div>
          </div>
          <div className="panel">
            <h3>GitHub</h3>
            {data.github ? <p className="mono" style={{ margin: 0 }}>{data.github.owner}/{data.github.repo}</p> : <p className="sub" style={{ margin: 0 }}>The project's origin is not on GitHub.</p>}
            <div className="hint">
              {data.has_token ? 'Posts a commit status and one comment per pull request.' : 'Add a GitHub token in Settings to report results on pull requests.'}
              {' '}Webhook {data.webhook.secret_set ? 'secret is set' : 'not set up yet'}.
            </div>
          </div>
          <div className="panel">
            <h3>Run CI now</h3>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <Combobox freeText whole style={{ flex: 1, minWidth: 0 }} ariaLabel="Branch or pull request" placeholder="Pick a branch or type #PR number" value={branch} onChange={setBranch}
                options={[...new Set([...(gitBranches?.local ?? []), ...(gitBranches?.remote_only ?? [])])].map((b) => ({ value: b, label: b }))} />
              <button className="primary" disabled={!branch.trim() || !can('developer')} onClick={start}><Icon name="play" /> Run</button>
            </div>
            <div className="hint">For a branch pushed to origin, or a pull request number.</div>
          </div>
        </div>
      )}

      <div className="panel" style={{ padding: 0 }}>
        {data && data.runs.length === 0 ? (
          <Empty>No CI runs yet. {data.settings.enabled ? 'Open a pull request, or run one above.' : 'Run one above, or turn CI on for pull requests in Settings.'}</Empty>
        ) : (
          <table>
            <thead><tr><th>Pull request or branch</th><th>Status</th><th>Changed</th><th>Downstream</th><th>Schema</th><th>Started</th><th>Took</th></tr></thead>
            <tbody>
              {data?.runs.map((r) => {
                const c = r.impact?.counts
                return (
                  <tr key={r.id} className="clickable" onClick={() => nav(`/p/${projectId}/ci/${r.id}`)}>
                    <td><b>{label(r)}</b><div className="hint">{r.author ? `${r.author} · ` : ''}{r.trigger.startsWith('manual') ? 'started by hand' : 'from GitHub'}{r.head_sha ? ` · ${r.head_sha.slice(0, 7)}` : ''}</div></td>
                    <td><Status value={r.status} />{!!r.impact?.breaking.length && <span className="badge b-bad" style={{ marginLeft: 4 }}>breaking?</span>}</td>
                    <td>{c ? c.added + c.modified + c.removed : ''}</td>
                    <td>{c ? c.downstream : ''}</td>
                    <td className="mono sub">{r.schema_name}</td>
                    <td className="sub">{fmtTime(r.created_at)}</td>
                    <td className="sub">{duration(r)}</td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </div>
    </>
  )
}

function SettingsForm({ projectId, info, onDone }: { projectId: string; info: CIInfo; onDone: () => void }) {
  const base = `/api/projects/${projectId}`
  const [s, setS] = useState<CISettings>(info.settings)
  const [err, setErr] = useState<string | null>(null)
  const [secret, setSecret] = useState<string | null>(null)
  const { data: envs } = useApi<Environment[]>(`${base}/environments`)
  const { data: conns } = useApi<{ connections: { name: string; type: string }[] }>(`${base}/connections`)
  const { data: jobs } = useApi<Job[]>(`${base}/jobs`)
  const set = (patch: Partial<CISettings>) => setS((x) => ({ ...x, ...patch }))
  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    try {
      await api.put(`${base}/ci/settings`, s)
      onDone()
    } catch (ex) {
      setErr((ex as Error).message)
    }
  }
  const newSecret = async () => {
    if (info.webhook.secret_set && !window.confirm('Make a new webhook secret? Webhooks using the old one stop working until you update them on GitHub.')) return
    try {
      setSecret((await api.post<{ secret: string }>('/api/ci/webhook-secret')).secret)
    } catch (ex) {
      setErr((ex as Error).message)
    }
  }
  return (
    <form className="panel" onSubmit={save} style={{ marginBottom: 16 }}>
      <h2>CI settings</h2>
      <ErrorBox error={err} />
      <label className="row chk" style={{ marginBottom: 12 }}>
        <input type="checkbox" checked={s.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> Check pull requests into the environments below (found within a minute; the webhook below makes it instant)
      </label>
      <div className="field" style={{ marginBottom: 12 }}>
        <label>Check pull requests into</label>
        <div className="row" style={{ gap: 14 }}>
          {envs?.filter((x) => x.kind !== 'development').map((x) => {
            const on = s.check_envs ? s.check_envs.includes(x.id) : x.kind === 'production'
            return (
              <label key={x.id} className="row chk">
                <input type="checkbox" checked={on} onChange={(e) => {
                  const cur = s.check_envs ?? (envs ?? []).filter((y) => y.kind === 'production').map((y) => y.id)
                  set({ check_envs: e.target.checked ? [...cur, x.id] : cur.filter((i) => i !== x.id) })
                }} /> {x.name} <span className="mono hint">({x.branch})</span>
              </label>
            )
          })}
        </div>
        <div className="hint">Each pull request is built in a temporary schema and compared with the environment it goes into. Add the <span className="mono">Eltmo CI</span> status to the branch's required checks on GitHub to block merges until it passes.</div>
      </div>
      <div className="grid g3">
        <div className="field">
          <label>Compare other pull requests with</label>
          <select value={s.compare_env_id ?? ''} onChange={(e) => set({ compare_env_id: e.target.value ? Number(e.target.value) : null })}>
            <option value="">Production (default)</option>
            {envs?.filter((x) => x.kind !== 'development').map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
        </div>
        <div className="field">
          <label>Build with connection</label>
          <select value={s.target ?? ''} onChange={(e) => set({ target: e.target.value || null })}>
            <option value="">The compared environment's</option>
            {conns?.connections.map((c) => <option key={c.name} value={c.name}>{c.name} ({c.type})</option>)}
          </select>
          <div className="hint">It must be able to read that environment's tables.</div>
        </div>
        <div className="field">
          <label>Schema prefix</label>
          <input className="mono" value={s.schema_prefix} onChange={(e) => set({ schema_prefix: e.target.value })} />
          <div className="hint">Pull request 42 builds into <span className="mono">{s.schema_prefix}_pr_42</span>.</div>
        </div>
        <div className="field">
          <label>Command</label>
          <select value={s.command} onChange={(e) => set({ command: e.target.value })}>
            <option value="build">dbt build</option><option value="run">dbt run</option><option value="test">dbt test</option>
          </select>
        </div>
        <div className="field"><label>Select</label><input className="mono" value={s.select} onChange={(e) => set({ select: e.target.value })} /></div>
        <div className="field">
          <label>When a pull request merges, run</label>
          <select value={s.merge_job_id ?? ''} onChange={(e) => set({ merge_job_id: e.target.value ? Number(e.target.value) : null })}>
            <option value="">Nothing</option>
            {jobs?.map((j) => <option key={j.id} value={j.id}>{j.name}</option>)}
          </select>
        </div>
      </div>
      <div className="row" style={{ gap: 18, margin: '4px 0 12px' }}>
        <label className="row chk"><input type="checkbox" checked={s.data_diff} onChange={(e) => set({ data_diff: e.target.checked })} /> Data diff, up to</label>
        <input style={{ width: 60 }} value={s.diff_limit} onChange={(e) => set({ diff_limit: Number(e.target.value.replace(/\D/g, '') || 0) })} /> models
        <label className="row chk"><input type="checkbox" checked={s.lint} onChange={(e) => set({ lint: e.target.checked })} /> SQL style check</label>
        <label className="row chk" title="Fail the commit status when the changed models have style problems"><input type="checkbox" checked={s.lint_blocks} disabled={!s.lint} onChange={(e) => set({ lint_blocks: e.target.checked })} /> Block on style problems</label>
        <label className="row chk"><input type="checkbox" checked={s.status_check} onChange={(e) => set({ status_check: e.target.checked })} /> Commit status</label>
        <label className="row chk"><input type="checkbox" checked={s.comment} onChange={(e) => set({ comment: e.target.checked })} /> Pull request comment</label>
        <label className="row chk"><input type="checkbox" checked={s.drop_on_close} onChange={(e) => set({ drop_on_close: e.target.checked })} /> Drop CI schemas when the pull request closes</label>
      </div>
      <div className="panel" style={{ background: 'var(--bg)', marginBottom: 12 }}>
        <h3>GitHub webhook</h3>
        <p className="hint" style={{ marginTop: 0 }}>
          In the repository on GitHub, open Settings, Webhooks, Add webhook. Payload URL <span className="mono">{info.webhook.url}</span>,
          content type <span className="mono">application/json</span>, the secret below, and the <b>Pull requests</b> event.
        </p>
        {secret ? (
          <div className="notice">Secret (shown once): <span className="mono">{secret}</span></div>
        ) : (
          <button type="button" onClick={newSecret}>{info.webhook.secret_set ? 'Make a new secret' : 'Make a secret'}</button>
        )}
      </div>
      <div className="row">
        <button className="primary" type="submit">Save</button>
        <button type="button" className="ghost" onClick={onDone}>Cancel</button>
      </div>
    </form>
  )
}

export function CIRunPage() {
  const { projectId, ciId } = useParams()
  const { can } = useSession()
  const { data: run, reload, error } = useApi<CIRun & { runs: RunSummary[]; markdown: string }>(`/api/ci/runs/${ciId}`)
  const [note, setNote] = useState<string | null>(null)
  const [tab, setTab] = useState<'impact' | 'diff' | 'style' | 'comment'>('impact')

  useEffect(() => {
    if (!live(run)) return
    const t = setInterval(reload, 2000)
    return () => clearInterval(t)
  }, [run, reload])

  if (!run) return <Pending error={error} />
  const diffs = run.data_diff ?? []
  return (
    <>
      <div className="page-head">
        <div>
          <div className="sub"><Link to={`/p/${projectId}/ci`}>Pull request CI</Link> /</div>
          <h1>{label(run)} <Status value={run.status} /></h1>
          <div className="sub">
            {run.pr_number ? <span className="mono">{run.head_ref}</span> : <>branch <span className="mono">{run.head_ref}</span></>}
            {run.head_sha && <> at <span className="mono">{run.head_sha.slice(0, 7)}</span></>}
            {run.base_ref && <> into <span className="mono">{run.base_ref}</span></>}
            {' · '}built in <span className="mono">{run.schema_name}</span>, compared with {run.compare_env ?? 'nothing'}
            {' · '}{fmtTime(run.created_at)}
          </div>
        </div>
        <ActionBar>
          {live(run) && <button onClick={() => api.post(`/api/ci/runs/${run.id}/cancel`).then(reload)}>Cancel</button>}
          {!live(run) && can('developer') && (
            <button onClick={() => api.post<CIRun>(`/api/projects/${projectId}/ci/runs`, run.pr_number ? { pr_number: run.pr_number } : { branch: run.head_ref })
              .then((r) => { window.location.href = `/p/${projectId}/ci/${r.id}` }).catch((e) => setNote(e.message))}>
              <Icon name="refresh" /> Run again
            </button>
          )}
          {!live(run) && can('admin') && (
            <button className="ghost" onClick={() => {
              if (window.confirm(`Drop the CI schemas of ${label(run)} and remove its checkout?`))
                api.post<{ dropped: string[] }>(`/api/ci/runs/${run.id}/cleanup`).then((r) => setNote(r.dropped.length ? `Dropped ${r.dropped.join(', ')}.` : 'Nothing to drop.')).catch((e) => setNote(e.message))
            }}>Drop CI schema</button>
          )}
        </ActionBar>
      </div>
      {run.error && <div className="error" style={{ marginBottom: 12 }}>{run.error}</div>}
      {run.impact?.governance?.breaking.length ? (
        <div className={run.impact.governance.needs_approval && !run.impact.governance.approved_by ? 'error' : 'notice'} style={{ marginBottom: 12 }}>
          <b>Breaking changes to public or contracted models</b>
          <ul style={{ margin: '6px 0 0 18px', padding: 0 }}>
            {run.impact.governance.breaking.map((b) => (
              <li key={b.unique_id}><span className="mono">{b.name}</span>: {b.reasons.join('; ')} (read by {b.reader_count}: {b.readers.slice(0, 5).join(', ')})</li>
            ))}
          </ul>
          <div className="hint" style={{ marginTop: 6 }}>{run.impact.governance.breaking[0].advice}</div>
          {run.impact.governance.approved_by
            ? <div style={{ marginTop: 6 }}>Approved by <b>{run.impact.governance.approved_by}</b>.</div>
            : run.impact.governance.needs_approval && (
              can('admin')
                ? <button style={{ marginTop: 8 }} onClick={() => api.post(`/api/ci/runs/${run.id}/approve-breaking`).then(reload).catch((e) => setNote(e.message))}>Approve these breaking changes</button>
                : <div style={{ marginTop: 6 }}>The pull request check stays red until a project admin approves them here.</div>
            )}
        </div>
      ) : null}
      {note && <div className="notice" style={{ marginBottom: 12 }}>{note}</div>}

      <div className="panel" style={{ padding: 0, marginBottom: 16 }}>
        <table>
          <thead><tr><th>Step</th><th>Status</th><th>Nodes</th><th>Took</th></tr></thead>
          <tbody>
            {run.runs.map((r) => (
              <tr key={r.id}>
                <td><Link to={`/p/${projectId}/runs/${r.id}`} className="mono">{r.command}</Link></td>
                <td><Status value={r.status} /></td>
                <td className="sub">{r.nodes ? `${r.passed} passed${r.failed ? `, ${r.failed} failed` : ''}${r.skipped ? `, ${r.skipped} skipped` : ''}` : ''}</td>
                <td className="sub">{fmtSecs(r.elapsed)}</td>
              </tr>
            ))}
            {run.runs.length === 0 && <tr><td colSpan={4} className="sub">{live(run) ? 'Checking out the code…' : 'No dbt steps ran.'}</td></tr>}
          </tbody>
        </table>
      </div>

      <div className="tabs" style={{ marginBottom: 12 }}>
        <button className={tab === 'impact' ? 'on' : ''} onClick={() => setTab('impact')}>Impact</button>
        <button className={tab === 'diff' ? 'on' : ''} onClick={() => setTab('diff')}>Data diff{diffs.length ? ` (${diffs.length})` : ''}</button>
        <button className={tab === 'style' ? 'on' : ''} onClick={() => setTab('style')}>SQL style{run.impact?.lint?.total ? ` (${run.impact.lint.total})` : ''}</button>
        <button className={tab === 'comment' ? 'on' : ''} onClick={() => setTab('comment')}>Pull request comment</button>
      </div>
      {tab === 'impact' && (run.impact ? <ImpactView projectId={projectId!} impact={run.impact} /> : <Empty>{live(run) ? 'Working out the impact…' : 'No impact analysis for this run.'}</Empty>)}
      {tab === 'style' && (
        <div className="panel">
          {run.impact?.lint ? <LintReport lint={run.impact.lint} /> : <Empty>{live(run) ? 'The SQL style check runs right after parsing.' : 'SQL style checking was off for this run. Turn it on in the CI settings.'}</Empty>}
        </div>
      )}
      {tab === 'diff' && (
        <div className="panel" style={{ padding: 0 }}>
          {run.data_diff ? <DataDiffView diffs={diffs} /> : <Empty>{live(run) ? 'The data diff runs after the build.' : 'No data diff: it needs a successful build and a deployed environment to compare with.'}</Empty>}
          <p className="hint" style={{ padding: '0 14px 12px' }}>Rows are matched on a column with a unique test. Add one to a model to see rows added, removed and changed.</p>
        </div>
      )}
      {tab === 'comment' && <pre className="panel mono" style={{ whiteSpace: 'pre-wrap' }}>{run.markdown}</pre>}
    </>
  )
}
