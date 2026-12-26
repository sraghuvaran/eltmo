import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, type Job, type JobRun } from '../api'
import { useSession } from '../components/auth'
import { ErrorBox, Status, fmtSecs, fmtTime, useApi, Pending } from '../components/common'
import { TRIGGER_LABEL } from '../components/jobs'
import { FailureBox } from '../components/FailureBox'
import { roleAtLeast } from '../components/auth'
import { ActionBar } from '../components/ui'
import { JobGraph } from '../components/JobGraph'
import { FollowEnv } from '../components/followEnv'
import { JobLineage } from '../components/JobLineage'

export default function JobRunPage() {
  const { projectId, jobRunId } = useParams()
  const navigate = useNavigate()
  const { can } = useSession()
  const { data: jr, error, reload } = useApi<JobRun>(`/api/job-runs/${jobRunId}`)
  const { data: job } = useApi<Job>(jr ? `/api/jobs/${jr.job_id}` : null, [jr?.job_id])
  const active = jr && ['queued', 'running', 'awaiting_approval'].includes(jr.status)
  const need = jr?.environment?.kind === 'production' ? 'admin' : 'developer'  // by hand, Production is for admins
  const canRun = job?.my_role ? roleAtLeast(job.my_role, need) : can(need)
  const [actionError, setActionError] = useState<string | null>(null)
  const act = async (fn: () => Promise<unknown>) => {
    setActionError(null)
    try { await fn() } catch (e) { setActionError((e as Error).message) }
  }

  useEffect(() => {
    if (!active) return
    const t = setInterval(reload, 2000)
    return () => clearInterval(t)
  }, [active, reload])

  if (!jr) return <Pending error={error} />
  // a job installs its dbt packages first when they changed; that run is not one of the job's own steps
  const steps = jr.steps ?? []
  const autoDeps = !!job && /^dbt deps\b/.test(steps[0]?.command ?? '') && !/^deps\b/.test(job.steps[0]?.command ?? '')
  // Safe publishing adds a `dbt parse` step of its own; it is not one of the job's steps either
  const autoParse = !!job && steps.some((x) => /^dbt parse\b/.test(x.command ?? '')) && !job.steps.some((x) => /^parse\b/.test(x.command ?? ''))
  // Eltmo writes the docs after a dbt job by itself, for the Catalog
  const autoDocs = !!job && steps.some((x) => /^dbt docs generate\b/.test(x.command ?? '')) && !job.steps.some((x) => /^docs generate\b/.test(x.command ?? ''))
  const done = steps.length - (autoDeps ? 1 : 0) - (autoParse ? 1 : 0) - (autoDocs ? 1 : 0)
  const pending = (job?.steps ?? []).slice(done).filter(() => jr.status === 'running' || jr.status === 'queued')

  return (
    <>
      <div className="page-head">
        <div>
          <h1>{jr.job_name} <span className="hint">#{jr.id}</span></h1>
          <div className="sub">
            Started {TRIGGER_LABEL[jr.trigger] ?? jr.trigger}{jr.triggered_by && jr.trigger !== 'schedule' ? ` by ${jr.triggered_by}` : ''} · {fmtTime(jr.started_at ?? jr.queued_at)}
            {jr.environment && <> · to <span className={'badge kind-badge ' + jr.environment.kind}>{jr.environment.name}</span></>}
            {jr.upstream_job_run_id && <> · after <Link to={`/p/${projectId}/jobs/runs/${jr.upstream_job_run_id}`}>run #{jr.upstream_job_run_id}</Link></>}
          </div>
        </div>
        <ActionBar>
          <Status value={jr.status} />
          {active && <button title="Fetch the latest status now (it also updates itself every 2 seconds)" onClick={reload}>Refresh</button>}
          {active && canRun && <button className="danger" onClick={() => act(async () => { await api.post(`/api/job-runs/${jr.id}/cancel`); reload() })}>Cancel</button>}
          {!active && canRun && jr.can_resume && <button className="primary" title="Skip the steps that passed and retry only the models that failed or were skipped" onClick={() => act(async () => { const n = await api.post<JobRun>(`/api/job-runs/${jr.id}/rerun`, {}); navigate(`/p/${projectId}/jobs/runs/${n.id}`) })}>Resume from failure</button>}
          {!active && canRun && <button onClick={() => act(async () => { const n = await api.post<JobRun>(`/api/jobs/${jr.job_id}/trigger`, jr.environment_id ? { environment_id: jr.environment_id } : {}); navigate(`/p/${projectId}/jobs/runs/${n.id}`) })}>Run again</button>}
          <button className="ghost" onClick={() => navigate(`/p/${projectId}/jobs/${jr.job_id}`)}>All runs of this job</button>
        </ActionBar>
      </div>
      <ErrorBox error={actionError} />
      <FollowEnv projectId={projectId!} env={jr.environment} what="run" pageKey={`jobrun:${jr.id}`} />
      {jr.publish_note && <div className="notice" style={{ marginBottom: 12 }}>{jr.publish_note}</div>}
      {jr.error && <div className={jr.status === 'success' || active ? 'notice' : 'error'} style={{ marginBottom: 12 }}>{jr.error}</div>}
      <div className="grid g4" style={{ marginBottom: 16 }}>
        <div className="panel stat"><div className="v">{fmtSecs(jr.elapsed)}</div><div className="l">Duration</div></div>
        <div className="panel stat"><div className="v">{done}{job ? ` of ${job.steps.length}` : ''}</div><div className="l">Steps run{autoDeps || autoDocs ? ` (plus ${[autoDeps && 'package install', autoDocs && 'docs'].filter(Boolean).join(' and ')})` : ''}</div></div>
        <div className="panel stat"><div className="v">{jr.attempt}{job && job.retries ? ` of ${job.retries + 1}` : ''}</div><div className="l">Attempts</div></div>
        <div className="panel stat"><div className="v">{fmtTime(jr.finished_at)}</div><div className="l">Finished</div></div>
      </div>
      {job && job.steps.length > 0 && <JobGraph job={job} jr={jr} projectId={projectId!} autoDeps={autoDeps || (!!job.deps_first && /^dbt deps\b/.test(steps[0]?.command ?? ''))} />}
      {job && job.kind !== 'deploy' && <JobLineage jobId={job.id} projectId={projectId!} runId={jr.id} live={!!active} tick={steps.length} title="Models in this run" />}
      <div className="panel">
        <h2>Steps</h2>
        <div className="timeline">
          {jr.steps?.map((s) => (
            <div className="tl" key={s.id}>
              <Status value={s.status} />
              <span className="mono">{s.command}</span>
              <span className="hint">{s.passed} passed · {s.failed} failed · {fmtSecs(s.elapsed)}</span>
              <Link to={`/p/${projectId}/runs/${s.id}`}>{['running', 'queued'].includes(s.status) ? 'Live log' : 'Log and results'}</Link>
              {s.failure && <div style={{ flexBasis: '100%' }}><FailureBox failure={s.failure} projectId={projectId!} runId={s.id} /></div>}
            </div>
          ))}
          {pending.map((s, i) => (
            <div className="tl" key={`p${i}`} style={{ opacity: 0.55 }}>
              <span className="badge">waiting</span><span className="mono">{s.command === 'dlt' ? `dlt run ${s.pipeline}` : s.command}{s.select ? ` --select ${s.select}` : ''}</span>
            </div>
          ))}
          {!done && !pending.length && <div className="hint">No steps ran{jr.status === 'skipped' ? ' because the job was already running' : ''}.</div>}
        </div>
      </div>
    </>
  )
}
