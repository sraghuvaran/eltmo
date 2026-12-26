import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { type Deployment, type Environment } from '../api'
import { Empty, ErrorBox, Status, fmtTime, useApi, Loading } from '../components/common'
import { ResizableGrid } from '../components/panes'
import { ActionBar } from '../components/ui'

const FILE_STATUS: Record<string, string> = { A: 'added', M: 'changed', D: 'deleted', R: 'renamed', C: 'copied' }

function DeploymentCard({ d, env, projectId }: { d: Deployment; env?: Environment; projectId: string }) {
  const [open, setOpen] = useState(false)
  const first = !d.previous_sha
  const ships = d.commits.length > 0 || first
  return (
    <div className={'deploy ' + (ships ? 'ships' : 'refresh')}>
      <div className="deploy-head">
        <Status value={d.status} />
        {env && <span className={'badge kind-badge ' + env.kind}>{env.name}</span>}
        <span className="mono">{d.commit_sha?.slice(0, 8) ?? 'no git'}</span>
        <b className="deploy-msg">{d.commit_message ?? d.job_name}</b>
        <span className="hint" style={{ marginLeft: 'auto', whiteSpace: 'nowrap' }}>{fmtTime(d.finished_at)}</span>
      </div>
      <div className="hint">
        {first ? 'First run here' : ships ? `${d.commits.length} new commit${d.commits.length === 1 ? '' : 's'}, ${d.files.length} file${d.files.length === 1 ? '' : 's'}` : 'Refresh, no code change'}
        {' · '}{d.job_name}{d.job_run_id && <> (<Link to={`/p/${projectId}/jobs/runs/${d.job_run_id}`}>run #{d.job_run_id}</Link>)</>}
        {' · started by '}{d.triggered_by ?? 'the scheduler'}
        {d.approved_by.length > 0 && <> · approved by <b>{d.approved_by.join(', ')}</b></>}
        {(d.commits.length > 0 || d.files.length > 0) && <> · <button className="link" onClick={() => setOpen(!open)}>{open ? 'Hide' : 'Show'} changes</button></>}
      </div>
      {open && (
        <div className="deploy-body">
          <div>
            {d.commits.map((c) => (
              <div key={c.sha} className="tl"><span className="mono">{c.sha.slice(0, 8)}</span> {c.subject} <span className="hint">{c.author} · {fmtTime(c.at)}</span></div>
            ))}
          </div>
          <div className="mono deploy-files">
            {d.files.map((f) => <div key={f.path}><span className={'fs fs-' + f.status}>{FILE_STATUS[f.status] ?? f.status}</span> {f.path}</div>)}
          </div>
        </div>
      )}
    </div>
  )
}

export default function Deployments() {
  const { projectId } = useParams()
  const [params, setParams] = useSearchParams()
  const env = params.get('env') ?? ''
  const changesOnly = params.get('all') !== '1'
  const { data: envs } = useApi<Environment[]>(`/api/projects/${projectId}/environments`)
  const qs = new URLSearchParams({ ...(env ? { environment_id: env } : {}), changes_only: String(changesOnly), limit: '200' })
  const { data: deps, error } = useApi<Deployment[]>(`/api/projects/${projectId}/deployments?${qs}`, [env, changesOnly])
  const { data: hist } = useApi<{ settings_changes: { id: number; at: string; username: string | null; method: string; path: string }[] }>(
    env ? `/api/environments/${env}/history` : null, [env])
  const deployEnvs = (envs ?? []).filter((e) => e.kind !== 'development')
  const set = (k: string, v: string) => { const p = new URLSearchParams(params); if (v) p.set(k, v); else p.delete(k); setParams(p, { replace: true }) }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>History</h1>
          <div className="sub">Every job run in each environment: the code it ran, what changed since the run before, and who started it. To undo a change, revert its pull request, then run the job again.</div>
        </div>
        <ActionBar>
          <select aria-label="Environment" value={env} onChange={(e) => set('env', e.target.value)}>
            <option value="">All environments</option>
            {deployEnvs.map((e) => <option key={e.id} value={e.id}>{e.name}</option>)}
          </select>
          <label className="row chk"><input type="checkbox" checked={changesOnly} onChange={(e) => set('all', e.target.checked ? '' : '1')} /> Code changes only</label>
        </ActionBar>
      </div>
      <ErrorBox error={error} />
      {!deps ? !error && <Loading /> : !deps.length ? (
        <Empty>{changesOnly ? 'No deployments with code changes yet.' : 'No deployments yet.'} A deployment is recorded each time a job runs in a staging or production environment.</Empty>
      ) : (
        <ResizableGrid id="deploy-side" side="right" def={300} min={220} max={560} align="start">
          <div className="panel deploys">
            {deps?.map((d) => <DeploymentCard key={d.id} d={d} env={envs?.find((e) => e.id === d.environment_id)} projectId={projectId!} />)}
          </div>
          {env && !!hist?.settings_changes.length && (
            <div className="panel">
              <h2>Settings and access changes</h2>
              {hist.settings_changes.map((c) => (
                <div key={c.id} style={{ padding: '6px 0', borderTop: '1px solid var(--line)' }}>
                  <div className="hint">{fmtTime(c.at)}</div>
                  <span><b>{c.username ?? 'someone'}</b> {c.path.includes('/grants') ? (c.method === 'DELETE' ? 'removed a grant' : 'changed access') : c.path.endsWith('/access') ? 'changed visibility' : 'changed settings'}</span>
                </div>
              ))}
            </div>
          )}
        </ResizableGrid>
      )}
    </>
  )
}
