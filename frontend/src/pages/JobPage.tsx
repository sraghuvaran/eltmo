import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Environment, type Job, type JobRun } from '../api'
import Icon from '../components/Icon'
import { roleAtLeast, useSession } from '../components/auth'
import { ErrorBox, Status, fmtSecs, fmtTime, useApi, Pending } from '../components/common'
import { TRIGGER_LABEL, describeCron } from '../components/jobs'
import { ActionBar } from '../components/ui'
import { FollowEnv } from '../components/followEnv'
import { JobLineage } from '../components/JobLineage'
import EnvVarsEditor, { type EnvVar } from '../components/EnvVarsEditor'

export const stepText = (s: Job['steps'][number]) =>
  s.command === 'dlt' ? `dlt ${s.pipeline}` : [s.command, s.select && `-s ${s.select}`].filter(Boolean).join(' ')

/** One job: what it runs, where and when, and every run it has had. */
export default function JobPage() {
  const { projectId, jobId } = useParams()
  const navigate = useNavigate()
  const { can } = useSession()
  const [tick, setTick] = useState(0)
  const { data: job, error: loadError } = useApi<Job>(`/api/jobs/${jobId}`, [tick])
  const { data: envs } = useApi<Environment[]>(`/api/projects/${projectId}/environments`)
  const [error, setError] = useState<string | null>(null)
  const [removal, setRemoval] = useState<{ url?: string; compare_url?: string; number?: number; branch: string; file: string; environment: string } | null>(null)
  const [saved, setSaved] = useState<{ path: string; yaml: string } | null>(null)
  const running = !!job?.runs?.some((r) => ['queued', 'running'].includes(r.status))
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => setTick((n) => n + 1), 3000)
    return () => clearInterval(t)
  }, [running])
  if (!job) return <Pending error={loadError} />
  const jobEnvs = (job.environment_ids ?? []).map((id) => envs?.find((e) => e.id === id)).filter(Boolean) as Environment[]
  const envName = (id?: number | null) => envs?.find((e) => e.id === id)?.name
  const mine = job.my_role ? roleAtLeast(job.my_role, 'developer') : can('developer')
  const fileJob = !!job.from_files && job.source !== 'repo-removed'  // edited through a pull request (a job made before files adopts the file with its name)
  const editable = job.kind !== 'deploy' && (fileJob ? (job.my_role ? roleAtLeast(job.my_role, 'developer') : can('developer')) : (!job.from_files || job.source === 'repo-removed') && (job.my_role ? roleAtLeast(job.my_role, jobEnvs.every((e) => e.kind === 'development') ? 'developer' : 'admin') : can('admin')))

  // a job no file defines, in an environment whose jobs are files (made by hand before that, or its file removed):
  // admins may still pause, resume or delete it here
  const legacy = job.kind !== 'deploy' && !!job.from_files && job.source !== 'repo' && (job.my_role ? roleAtLeast(job.my_role, 'admin') : can('admin'))
  const adminHere = job.my_role ? roleAtLeast(job.my_role, 'admin') : can('admin')
  const canRun = jobEnvs.some((e) => e.kind === 'production') ? adminHere : mine
  const inApp = legacy || (editable && !job.from_files)  // no file in the repo decides: pause and delete work right here
  const setEnabled = async (enabled: boolean) => {
    setError(null)
    try { await api.post(`/api/jobs/${job.id}/enabled`, { enabled }); setTick((n) => n + 1) } catch (e) { setError((e as Error).message) }
  }
  const remove = async () => {
    if (!window.confirm(`Delete the job "${job.name}"? Its run history is deleted too.`)) return
    setError(null)
    try { await api.del(`/api/jobs/${job.id}`); navigate(`/p/${projectId}/jobs`) } catch (e) { setError((e as Error).message) }
  }
  const removeFile = async () => {
    if (!window.confirm(`Open a pull request that removes the job "${job.name}" (${job.source_file})? It keeps running until that is merged.`)) return
    setError(null)
    try { setRemoval(await api.post(`/api/jobs/${job.id}/propose-removal`)) } catch (e) { setError((e as Error).message) }
  }
  const saveAsFile = async () => {
    setError(null)
    try {
      setSaved(await api.post<{ path: string; yaml: string }>(`/api/jobs/${job.id}/save-as-file`, {}))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  // a Development job goes to the next environment in the chain (the list is in that order)
  const nextEnv = job.kind !== 'deploy' && jobEnvs.length === 1 && jobEnvs[0].kind === 'development' ? envs?.find((e) => e.kind !== 'development') : undefined
  const canSend = !!nextEnv && (nextEnv.role ? roleAtLeast(nextEnv.role, nextEnv.jobs_from_files ? 'developer' : 'admin') : can('admin'))

  const run = async () => {
    setError(null)
    try {
      const jr = await api.post<JobRun>(`/api/jobs/${job.id}/trigger`, {})
      if (jr.status === 'skipped') setError(jr.error)
      else navigate(`/p/${projectId}/jobs/runs/${jr.id}`)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <Link to={`/p/${projectId}/jobs`} className="hint">← All jobs</Link>
          <h1>{job.name} {!job.enabled && <span className="badge b-warn">paused</span>}</h1>
          <div className="sub">
            {job.kind === 'deploy' ? 'Built-in: deploys this environment whenever its branch changes. ' : ''}
            {job.description}
          </div>
        </div>
        <ActionBar>
          {canRun && <button className="primary" onClick={() => run()}><Icon name="play" size={13} /> Run now</button>}
          {canSend && nextEnv && <button onClick={() => navigate(`/p/${projectId}/jobs/new?env=${nextEnv.id}&from=${job.id}`)}
            title={`Opens the job form for ${nextEnv.name}, filled in from this job${nextEnv.jobs_from_files ? '. Saving it opens a pull request' : ''}`}>Send to {nextEnv.name}</button>}
          {mine && !fileJob && job.kind !== 'deploy' && <button className="ghost" onClick={saveAsFile} title="Write this job as a file in your branch, to commit on the Git page together with your models"><Icon name="file" size={13} /> Save as file</button>}
          {editable && <button className="ghost" onClick={() => navigate(`/p/${projectId}/jobs/${job.id}/edit`)}>Edit</button>}
          {inApp && <button className="ghost" onClick={() => setEnabled(!job.enabled)}>{job.enabled ? 'Pause' : 'Resume'}</button>}
          {inApp && <button className="ghost danger" onClick={remove}>Delete</button>}
          {job.source === 'repo' && editable && <button className="ghost danger" onClick={removeFile} title="Opens a pull request that removes the job's file">Delete</button>}
        </ActionBar>
      </div>
      {jobEnvs.length === 1 && <FollowEnv projectId={projectId!} env={jobEnvs[0]} what="job" pageKey={`job:${job.id}`} />}
      <ErrorBox error={error} />
      {job.source === 'repo' && <div className="panel hint" style={{ marginBottom: 12 }}>Defined by <span className="mono">{job.source_file}</span> in the repo. Edit and Delete open a pull request; the change is live when it is merged.</div>}
      {legacy && job.source !== 'repo-removed' && <div className="panel hint" style={{ marginBottom: 12 }}>No file in the repo defines this job yet: it was made before jobs here became files. Edit opens a pull request that adds its file; when merged, the job keeps its history and runs from the file. Until then you can pause or delete it.</div>}
      {job.source === 'repo-removed' && <div className="panel hint" style={{ marginBottom: 12 }}>Its file was removed from the branch, so the job is paused. Delete it, or add the file back.</div>}
      {removal && (
        <div className="panel" style={{ marginBottom: 12 }}>
          <b>{removal.url ? `Pull request #${removal.number} opened` : 'Branch pushed: finish the pull request on GitHub'}</b>
          <div className="hint">It removes <span className="mono">{removal.file}</span> from <span className="mono">{removal.branch}</span>. When it is merged the job stops running in {removal.environment}; delete it here afterwards to clear its run history too.</div>
          {(removal.url || removal.compare_url) && <a className="button primary" style={{ marginTop: 8 }} href={removal.url || removal.compare_url} target="_blank" rel="noreferrer">{removal.url ? 'Open the pull request' : 'Open GitHub to create it'}</a>}
        </div>
      )}
      {saved && (
        <div className="panel" style={{ marginBottom: 12 }}>
          <b>Saved <span className="mono">{saved.path}</span> in your workspace.</b>
          <div className="hint">It now shows on the <Link to={`/p/${projectId}/git`}>Git page</Link>: commit it with your models and send your branch on from <Link to={`/p/${projectId}/deploy`}>Deploy</Link>. The job appears in each environment once that is merged there.</div>
          <pre className="mono" style={{ fontSize: 12, margin: '8px 0 0', overflow: 'auto' }}>{saved.yaml}</pre>
        </div>
      )}
      <div className="panel" style={{ marginBottom: 16 }}>
        <div className="grid g3">
          <div><div className="hint">Runs in</div>{jobEnvs.length ? jobEnvs.map((e) => <span key={e.id} className={'badge kind-badge ' + e.kind} style={{ marginRight: 4 }}>{e.name}</span>) : 'the shared main checkout'}</div>
          <div><div className="hint">When</div>{job.depends_on.length ? 'After other jobs' : job.kind === 'deploy' ? 'On every merge' : describeCron(job.schedule, job.timezone)}{job.next_run_at && job.enabled ? <div className="hint">next {fmtTime(job.next_run_at)}</div> : null}</div>
          <div><div className="hint">Steps</div><span className="mono" style={{ fontSize: 12 }}>{job.kind === 'deploy' ? 'dlt loads → deps → build' : job.steps.map(stepText).join(' → ')}</span></div>
        </div>
      </div>
      {fileJob && job.kind !== 'deploy' && adminHere && <AppSettings key={`${job.id}:${tick}`} job={job} onSaved={() => setTick((n) => n + 1)} />}
      {job.kind !== 'deploy' && <JobLineage jobId={job.id} projectId={projectId!} runId={job.runs?.[0]?.id} tick={tick} title={job.runs?.[0] ? `Models in this job (colours from run #${job.runs[0].id})` : 'Models this job will run'} />}
      <div className="panel">
        <div className="spread"><h2>Runs</h2><button className="ghost" onClick={() => setTick((n) => n + 1)}><Icon name="refresh" size={14} /> Refresh</button></div>
        {!job.runs?.length ? <p className="hint">No runs yet.</p> : (
          <div className="table-wrap">
            <table>
              <thead><tr><th>#</th><th>Status</th>{jobEnvs.length > 1 && <th>Environment</th>}<th>Commit</th><th>Started</th><th>Duration</th><th>Trigger</th></tr></thead>
              <tbody>
                {job.runs.map((r) => (
                  <tr key={r.id} className="click" onClick={() => navigate(`/p/${projectId}/jobs/runs/${r.id}`)}>
                    <td className="nowrap">#{r.id}</td>
                    <td><Status value={r.status} />{r.status === 'error' && r.error && <div className="hint" style={{ maxWidth: 360 }}>{r.error.slice(0, 160)}</div>}</td>
                    {jobEnvs.length > 1 && <td>{envName(r.environment_id) ?? '–'}</td>}
                    <td className="mono">{r.commit_sha?.slice(0, 7) ?? '–'}</td>
                    <td>{fmtTime(r.started_at ?? r.queued_at)}</td><td>{fmtSecs(r.elapsed)}</td>
                    <td>{TRIGGER_LABEL[r.trigger] ?? r.trigger}{r.triggered_by && r.trigger !== 'schedule' ? ` · ${r.triggered_by}` : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  )
}

/** What a file job keeps in Eltmo and not in the repo: its variables (secrets) and alert webhook. */
function AppSettings({ job, onSaved }: { job: Job; onSaved: () => void }) {
  const [vars, setVars] = useState<EnvVar[]>(job.env_vars ?? [])
  const [url, setUrl] = useState(job.notify_url ?? '')
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const save = async () => {
    setError(null)
    try {
      await api.put(`/api/jobs/${job.id}/app-settings`, { env_vars: vars.filter((v) => v.name.trim()), notify_url: url || null })
      onSaved()
    } catch (e) { setError((e as Error).message) }
  }
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <div className="spread">
        <h2 style={{ margin: 0 }}>Variables and alert webhook <span className="hint" style={{ fontWeight: 400 }}>{job.env_vars?.length ?? 0} variable{job.env_vars?.length === 1 ? '' : 's'}{job.notify_url ? ', webhook set' : ''}</span></h2>
        <button className="ghost" onClick={() => setOpen(!open)}>{open ? 'Close' : 'Edit'}</button>
      </div>
      {open && <>
        <p className="hint">Kept in Eltmo, not in the job's file, because they can hold secrets. Saved right away, no pull request.</p>
        <ErrorBox error={error} />
        <EnvVarsEditor value={vars} onChange={setVars} />
        <div className="field" style={{ marginTop: 12 }}><label htmlFor="job-webhook">Alert webhook</label><input id="job-webhook" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://hooks.slack.com/services/…" /></div>
        <button className="primary" onClick={save}>Save variables</button>
      </>}
    </div>
  )
}
