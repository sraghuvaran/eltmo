import { useEffect, useState, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { api, askBringBack, setEnv, type DeployLane } from '../api'
import Icon from '../components/Icon'
import { useSession } from '../components/auth'
import { ErrorBox, Status, useApi, Loading } from '../components/common'
import { askConfirm } from '../components/confirm'
import { ActionBar } from '../components/ui'

type Overview = { lanes: DeployLane[]; github: boolean }
type Pr = NonNullable<DeployLane['prs_in']>[number]

type CheckInfo = { id: number; status: string; head_sha: string | null; summary: string }
const CHECK_BADGE: Record<string, [string, string]> = {
  success: ['b-ok', 'Checks passed'], failed: ['b-bad', 'Checks failed'], error: ['b-bad', 'Checks could not run'],
  queued: ['b-accent', 'Checks queued'], running: ['b-accent', 'Checks running'], cancelled: ['', 'Checks cancelled'],
}

const sendAgain = (message: string) => askConfirm(message, 'Send it again')

const short = (sha?: string | null) => (sha ? sha.slice(0, 7) : '')

/** A pull request into an environment's branch, with an inline two-step merge. */
// a promote pull request comes from the lower branch, or from the promote branch Eltmo makes when
// the two branches' histories differ (see github_flow._promote_head)
const isPromote = (head: string, lane: DeployLane) =>
  !!lane.promote_from && (head === lane.promote_from.branch || head === `promote/${lane.promote_from.branch}-to-${lane.branch}`)

function PrRow({ pr, projectId, promote, check, onDone, onRepromote }: {
  pr: Pr; projectId: string; promote: boolean; check?: CheckInfo; onDone: (msg: string) => void; onRepromote?: () => void
}) {
  const [sure, setSure] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const merge = async () => {
    setBusy(true)
    setError(null)
    try {
      // a promote keeps the branches' shared history (merge commit); a feature branch is squashed
      const merged = await askBringBack(sendAgain, (again) => api.post(`/api/projects/${projectId}/git/pulls/${pr.number}/merge`,
        { method: promote ? 'merge' : 'squash', delete_branch: /^(release|rollback)\//.test(pr.head), ...again }))
      if (merged === null) { setSure(false); return }
      onDone(`Merged #${pr.number}. The code is on ${pr.base} now.`)
    } catch (e) {
      setError((e as Error).message)
      setSure(false)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="dl-pr">
      <div>
        <a href={pr.url} target="_blank" rel="noreferrer"><b>#{pr.number}</b> {pr.title}</a>
        <div className="hint"><span className="mono">{pr.head}</span> → <span className="mono">{pr.base}</span>{pr.opened_by ? ` · ${pr.opened_by}` : pr.author ? ` · ${typeof pr.author === 'string' ? pr.author : pr.author.login}` : ''}{pr.draft ? ' · draft' : ''}</div>
        {check && (
          <div className="hint" style={{ marginTop: 4 }}>
            <Link to={`/p/${projectId}/ci/${check.id}`}>
              <span className={'badge ' + (CHECK_BADGE[check.status]?.[0] ?? '')}>{CHECK_BADGE[check.status]?.[1] ?? check.status}</span>
            </Link>{' '}{check.summary}{check.head_sha && check.head_sha !== pr.head_sha ? ' (an older commit)' : ''}
          </div>
        )}
        {error && <div className="error">{error}</div>}
        {error && promote && onRepromote && /conflict/i.test(error) && (
          <button className="primary" style={{ marginTop: 6 }} onClick={onRepromote}>Replace it with a clean promote pull request</button>
        )}
      </div>
      {!pr.draft && (sure ? (
        <span className="row" style={{ gap: 6 }}>
          <button className="primary" disabled={busy} onClick={merge}>{busy ? 'Merging…' : 'Yes, merge'}</button>
          <button className="ghost" disabled={busy} onClick={() => setSure(false)}>Cancel</button>
        </span>
      ) : (
        <button onClick={() => setSure(true)}>Merge</button>
      ))}
    </div>
  )
}

/** The developer's lane: one next step at a time, done right here. */
function YourWork({ dev, first, projectId, canDev, onChange }: {
  dev: DeployLane; first?: DeployLane; projectId: string; canDev: boolean; onChange: (note: string) => void
}) {
  const [name, setName] = useState('feature/')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const target = first?.branch ?? 'stage'
  const run = async (fn: () => Promise<string>) => {
    setBusy(true)
    setError(null)
    try {
      onChange(await fn())
      window.dispatchEvent(new Event('eltmo:git'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const startBranch = () => run(async () => {
    const r = await api.post<{ branch: string; from: string | null }>(`/api/projects/${projectId}/deploy/start-branch`, { name: name.trim() })
    setName('feature/')
    return `You are on ${r.branch}${r.from ? `, started from the latest ${r.from}` : ''}. Make your change in Develop.`
  })
  const openPr = (title: string) => api.post<{ number: number; manual?: boolean; compare_url?: string }>(`/api/projects/${projectId}/git/pull-request`, { title, base: target })
  const send = () => run(async () => {
    let title = dev.last_subject || dev.branch || ''
    if (dev.changes) {
      await api.post(`/api/projects/${projectId}/git/commit`, { message: message.trim() })
      title = message.trim()
      setMessage('')
    }
    const pr = await openPr(title)
    if (pr.manual && pr.compare_url) {
      window.open(pr.compare_url, '_blank', 'noopener')
      return `Pushed. GitHub's new pull request page opened in another tab: press Create pull request there. (Connect the GitHub App in Settings to open pull requests from here.)`
    }
    return `Opened pull request #${pr.number} into ${target}. Merge it in the ${first?.name ?? 'first environment'} lane to put the code on ${target}.`
  })
  const push = () => run(async () => {
    await api.post(`/api/projects/${projectId}/git/push`, {})
    return `Pushed. Pull request #${dev.open_pr!.number} now has your new commits.`
  })
  const commitPush = () => run(async () => {
    await api.post(`/api/projects/${projectId}/git/commit`, { message: message.trim() })
    await api.post(`/api/projects/${projectId}/git/push`, {})
    setMessage('')
    return `Committed and pushed. Pull request #${dev.open_pr!.number} now has your change.`
  })

  const newBranch = (
    <div className="dl-form">
      <input aria-label="New branch name" value={name} onChange={(e) => setName(e.target.value)} placeholder="feature/my-change" />
      <button className="primary" disabled={busy || !/^[\w./-]+$/.test(name.trim()) || name.trim().endsWith('/')} onClick={startBranch}>
        <Icon name="branch" size={14} /> Start branch
      </button>
    </div>
  )
  const commitBox = (label: string, action: () => void) => (
    <div className="dl-form dl-form-col">
      <input aria-label="Describe your change" value={message} onChange={(e) => setMessage(e.target.value)} placeholder="Describe your change" />
      <button className="primary" disabled={busy || !message.trim()} onClick={action}>{busy ? 'Working…' : label}</button>
    </div>
  )

  let body: ReactNode
  if (!dev.branch) body = <div className="hint">{dev.error ?? 'Your workspace is not in git.'}</div>
  else if (dev.on_shared_branch) {
    body = (
      <>
        <div className="dl-warn">You are on <span className="mono">{dev.branch}</span>, {dev.on_shared_branch === dev.branch ? 'the project\'s main branch' : `the branch ${dev.on_shared_branch} deploys`}. Start your own branch for a change; it begins from the latest <span className="mono">{target}</span>{dev.changes ? ' and takes your uncommitted changes along' : ''}.</div>
        {canDev && newBranch}
      </>
    )
  } else if (dev.open_pr) {
    body = (
      <>
        <div className="dl-ok">Pull request <a href={dev.open_pr.url} target="_blank" rel="noreferrer">#{dev.open_pr.number}</a> into <span className="mono">{dev.open_pr.base}</span> is open. Merge it in the {first?.name ?? 'Staging'} lane →</div>
        {!!dev.changes && <><div className="hint"><Link to={`/p/${projectId}/git`}>{dev.changes} uncommitted change{dev.changes === 1 ? '' : 's'}</Link> not in it yet.</div>{canDev && commitBox('Commit and add to the pull request', commitPush)}</>}
        {!dev.changes && !!dev.ahead && canDev && <button disabled={busy} onClick={push}><Icon name="upload" size={14} /> Push {dev.ahead} new commit{dev.ahead === 1 ? '' : 's'} to the pull request</button>}
      </>
    )
  } else if (dev.merged_pr && !dev.changes) {
    body = (
      <>
        <div className="dl-ok">Merged into <span className="mono">{dev.merged_pr.base}</span> in <a href={dev.merged_pr.url} target="_blank" rel="noreferrer">#{dev.merged_pr.number}</a>. Start a new branch for your next change.</div>
        {canDev && newBranch}
      </>
    )
  } else if (dev.changes) {
    body = (
      <>
        <div className="hint"><Link to={`/p/${projectId}/git`}>{dev.changes} uncommitted change{dev.changes === 1 ? '' : 's'}</Link>. Tested in <Link to={`/p/${projectId}/develop`}>Develop</Link>? Send {dev.changes === 1 ? 'it' : 'them'} to {first?.name ?? 'Staging'}:</div>
        {canDev && first && commitBox(`Commit and open pull request to ${first.name}`, send)}
      </>
    )
  } else if (dev.new_commits === 0) {
    body = dev.already_on ? <div className="hint">This work is already on <span className="mono">{target}</span> ({dev.already_on}). Start a new branch in <Link to={`/p/${projectId}/develop`}>Develop</Link> for your next change.</div> : <div className="hint">Nothing new compared with <span className="mono">{target}</span> yet. Make your change in <Link to={`/p/${projectId}/develop`}>Develop</Link>, then come back here to send it.</div>
  } else {
    const unsent = !!dev.ahead || !dev.upstream
    body = (
      <>
        <div className="hint">{unsent ? `${dev.ahead ? `${dev.ahead} commit${dev.ahead === 1 ? '' : 's'}` : 'Your commits'} not pushed yet.` : 'Everything is committed and pushed.'}</div>
        {canDev && first && <button className="primary" disabled={busy} onClick={send}><Icon name="pr" size={14} /> {unsent ? 'Push and open' : 'Open'} a pull request to {first.name}</button>}
      </>
    )
  }
  // a warning, not a block: the change was edited after its last successful dbt build in Development
  const unbuilt = dev.dev_build && !dev.dev_build.built && !dev.open_pr && !(dev.merged_pr && !dev.changes) && !dev.on_shared_branch && (!!dev.changes || dev.new_commits !== 0) ? (
    <div className="dl-warn" data-testid="unbuilt">
      {dev.dev_build.last_build ? 'Changed since your last successful build' : 'Not built yet'} in Development
      ({dev.dev_build.changed} dbt file{dev.dev_build.changed === 1 ? '' : 's'} changed). Build it in <Link to={`/p/${projectId}/develop`}>Develop</Link> before you send it; you can still open the pull request.
    </div>
  ) : null
  return (
    <section className="dl-lane dl-development">
      <header><span className="badge kind-badge development">You</span><h2>Your work</h2></header>
      {dev.branch && <div className="dl-row"><Icon name="branch" size={14} /> <span className="mono">{dev.branch}</span></div>}
      {unbuilt}
      {body}
      {error && <div className="error">{error}</div>}
      <ol className="dl-steps hint">
        <li>Start a branch, then build and test in <Link to={`/p/${projectId}/develop`}>Develop</Link>.</li>
        <li>Commit and open a pull request to <span className="mono">{target}</span>, right here.</li>
        <li>Merge it. Then run {first?.name ?? 'the environment'}’s job to build it there.</li>
      </ol>
    </section>
  )
}

type Feature = { number: number; title: string; head: string; url: string; files: number; after: number[]; open_pr: { number: number; url: string } | null }

/** Features merged into the lower environment that this one lacks, each with its own "send on its own" button. */
function FeatureList({ lane, projectId, tick, canDev, onSent }: {
  lane: DeployLane; projectId: string; tick: number; canDev: boolean; onSent: (msg: string) => void
}) {
  const from = lane.promote_from!
  const { data, error } = useApi<{ features: Feature[]; already_in: number }>(
    `/api/projects/${projectId}/git/promote/features?from_env=${from.id}&to_env=${lane.id}`, [tick])
  const [busy, setBusy] = useState<number | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (error || !data?.features.length) return null
  const send = async (f: Feature) => {
    setBusy(f.number)
    setErr(null)
    try {
      const pr = await api.post<{ number: number; already_open?: boolean; manual?: boolean; compare_url?: string }>(
        `/api/projects/${projectId}/git/promote/feature`, { from_env: from.id, to_env: lane.id, number: f.number })
      onSent(pr.already_open ? `A pull request for #${f.number} is already open (#${pr.number}). Merge it below.`
        : `Opened pull request #${pr.number} with just #${f.number}. Merge it below to put it in ${lane.name}.`)
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(null)
    }
  }
  return (
    <div className="dl-block">
      <div className="dl-label">Features in {from.name}, not in {lane.name} ({data.features.length})</div>
      {err && <div className="dl-warn">{err}</div>}
      {data.features.map((f) => (
        <div key={f.number} className="dl-job">
          <a href={f.url} target="_blank" rel="noreferrer">#{f.number} {f.title}</a>
          <span className="hint">{f.files} file{f.files === 1 ? '' : 's'}{f.after.length ? ` · shares files with ${f.after.map((n) => '#' + n).join(', ')}, send ${f.after.length > 1 ? 'those' : 'that'} first` : ''}</span>
          {f.open_pr ? <a href={f.open_pr.url} target="_blank" rel="noreferrer">PR #{f.open_pr.number} open</a>
            : canDev && <button className="ghost" disabled={busy === f.number} onClick={() => send(f)}>Send to {lane.name}</button>}
        </div>
      ))}
      <div className="hint">Opens a pull request with only that feature, so the others stay in {from.name}.</div>
    </div>
  )
}

export default function Deploy() {
  const { projectId } = useParams()
  const navigate = useNavigate()
  const { can } = useSession()
  const [tick, setTick] = useState(0)
  const { data, error: loadError, loading } = useApi<Overview>(`/api/projects/${projectId}/deploy`, [tick])
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const refresh = () => setTick((t) => t + 1)
  const lanes = data?.lanes ?? []
  const { data: checks } = useApi<{ enabled: boolean; pulls: Record<string, CheckInfo> }>(`/api/projects/${projectId}/ci/pulls`, [tick])
  const [watchUntil, setWatchUntil] = useState(0)
  const watching = lanes.some((l) => l.jobs?.some((j) => j.running)) || Date.now() < watchUntil
  useEffect(() => {
    if (!watching) return
    const t = setTimeout(refresh, 5000)  // follow a deploy that is starting or running
    return () => clearTimeout(t)
  }, [watching, data])
  const checking = Object.values(checks?.pulls ?? {}).some((c) => c.status === 'queued' || c.status === 'running')
  useEffect(() => {
    if (!checking) return
    const t = setTimeout(refresh, 8000)  // follow pull request checks that are running
    return () => clearTimeout(t)
  }, [checking, checks])
  const dev = lanes.find((l) => l.kind === 'development')
  const envLanes = lanes.filter((l) => l.kind !== 'development')
  const first = envLanes[0]

  const act = async (key: string, fn: () => Promise<string | null>) => {
    setBusy(key)
    setError(null)
    setNote(null)
    try {
      setNote(await fn())
      refresh()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(null)
    }
  }
  const promote = (lane: DeployLane) => act(`promote-${lane.id}`, async () => {
    const pr = await askBringBack(sendAgain, (again) => api.post<{ number: number; already_open?: boolean; replaced?: number; manual?: boolean; compare_url?: string }>(`/api/projects/${projectId}/git/promote`,
      { from_env: lane.promote_from!.id, to_env: lane.id, ...again }))
    if (!pr) return null
    if (pr.manual && pr.compare_url) {
      window.open(pr.compare_url, '_blank', 'noopener')
      return `GitHub's new pull request page opened in another tab: press Create pull request there, then merge it on GitHub.`
    }
    return pr.already_open ? `Pull request #${pr.number} is already open. Merge it below.` : `Opened pull request #${pr.number}${pr.replaced ? ` (it replaces #${pr.replaced}, which would have conflicted)` : ''}. Merge it below to move the code.`
  })
  // run a job here without leaving the page: after a merge, this is how the new code gets built
  const runJob = (lane: DeployLane, job: { id: number; name: string }) => act(`run-${lane.id}-${job.id}`, async () => {
    const jr = await api.post<{ id: number }>(`/api/jobs/${job.id}/trigger`, { environment_id: lane.id })
    return `Started ${job.name} in ${lane.name} (run #${jr.id}).`
  })
  const browse = (lane: DeployLane) => { setEnv(projectId!, String(lane.id)); navigate(`/p/${projectId}/catalog`) }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Deploy</h1>
          <div className="sub">
            Code moves left to right through pull requests: merging one puts the code on that environment's branch. Nothing runs because of a merge; each environment's <Link to={`/p/${projectId}/jobs`}>jobs</Link> run its latest code.
          </div>
        </div>
        <ActionBar>
          <Link className="button ghost" to={`/p/${projectId}/deployments`}><Icon name="history" size={14} /> History</Link>
          <button className="ghost" onClick={refresh} disabled={loading}><Icon name="refresh" size={14} /> Refresh</button>
        </ActionBar>
      </div>
      <ErrorBox error={error ?? loadError} />
      {!data && !loadError && <Loading />}
      {note && <div className="notice">{note}</div>}
      {data && !envLanes.length && (
        <div className="panel">
          <p>There is no deploy environment yet (Production, or Staging, QA and so on). Add one under <Link to={`/p/${projectId}/environments`}>Environments</Link>: a name, the git branch it deploys and its database connection.</p>
        </div>
      )}

      <div className="dl-lanes">
        {dev && <YourWork dev={dev} first={first} projectId={projectId!} canDev={can('developer')} onChange={(m) => { setNote(m); refresh() }} />}

        {envLanes.map((lane) => {
          const fromPromote = !!lane.promote_from
          const prs = lane.prs_in ?? []
          const promoteOpen = fromPromote && prs.some((p) => isPromote(p.head, lane))
          return (
            <section key={lane.id} className={'dl-lane dl-' + lane.kind}>
              <header>
                <span className={'badge kind-badge ' + lane.kind}>{lane.kind === 'production' ? 'Prod' : 'Pre-prod'}</span>
                <h2>{lane.name}</h2>
                {lane.jobs?.some((j) => j.running) ? <span className="badge b-accent">job running</span>
                  : lane.jobs?.some((j) => j.last_run?.status === 'error') ? <span className="badge b-bad">a job failed</span> : null}
              </header>
              <div className="dl-row"><Icon name="branch" size={14} /> <span className="mono">{lane.branch}</span> <span className="hint">· connection {lane.target ?? 'default'}</span></div>
              {!!lane.shares_database_with?.length && (
                <div className="dl-warn">Writes to the same database as {lane.shares_database_with.join(', ')}. Give it its own under <Link to={`/p/${projectId}/environments`}>Environments</Link>.</div>
              )}

              <div className="dl-block">
                <div className="dl-label">Code on {lane.branch}</div>
                {lane.head ? <div><span className="mono">{short(lane.head.sha)}</span> {lane.head.subject}</div> : <div className="hint">The branch has no commits yet.</div>}
              </div>

              {!!lane.to_promote?.length && (
                <div className="dl-block">
                  <div className="dl-label">In {lane.promote_from?.name}, not here yet</div>
                  {lane.to_promote.slice(0, 5).map((c) => <div key={c.sha} className="hint"><span className="mono">{short(c.sha)}</span> {c.subject}</div>)}
                  {lane.to_promote.length > 5 && <div className="hint">and {lane.to_promote.length - 5} more</div>}
                </div>
              )}

              {lane.rolled_back?.map((r) => (
                <div key={r.release_id} className="dl-warn">
                  Rolled back here, still in {lane.promote_from?.name}: <Link to={`/p/${projectId}/releases?env=${lane.id}`}>{r.title}</Link>. Promoting would bring it back, so Eltmo asks first.
                </div>
              ))}

              {lane.promote_from && !!lane.to_promote?.length && (
                <FeatureList lane={lane} projectId={projectId!} tick={tick} canDev={can('developer')}
                  onSent={(m) => { setNote(m); refresh() }} />
              )}

              {!!prs.length && (
                <div className="dl-block">
                  <div className="dl-label">Pull requests waiting to merge</div>
                  {prs.map((pr) => <PrRow key={pr.number} pr={pr} projectId={projectId!} promote={fromPromote && isPromote(pr.head, lane)} check={checks?.pulls?.[String(pr.number)]}
                    onDone={(m) => { setNote(m); setWatchUntil(Date.now() + 90_000); setTimeout(refresh, 1500) }}  onRepromote={() => promote(lane)} />)}
                </div>
              )}

              {lane.promote_from && (promoteOpen ? null : lane.to_promote?.length ? (can('developer') && (
                <div className="dl-actions">
                  <button className="primary" disabled={busy === `promote-${lane.id}`} onClick={() => promote(lane)}>
                    <Icon name="pr" size={14} /> Promote {lane.promote_from.name} to {lane.name}
                  </button>
                </div>
              )) : <div className="hint">Same code as {lane.promote_from.name}.</div>)}

              <div className="dl-block">
                <div className="dl-label">Jobs here</div>
                {lane.jobs?.length ? lane.jobs.map((j) => (
                  <div key={j.id} className="dl-job">
                    <Link to={`/p/${projectId}/jobs/${j.id}`}>{j.name}</Link>
                    <span className="hint">{!j.enabled ? 'paused' : [j.schedule && 'scheduled', j.run_on_change && 'on branch change', j.data_triggers?.length ? 'when data arrives' : ''].filter(Boolean).join(' · ') || 'by hand'}</span>
                    {j.running ? <span className="badge b-accent">running</span>
                      : j.last_run ? <Link to={`/p/${projectId}/jobs/runs/${j.last_run.id}`}><Status value={j.last_run.status} /></Link> : <span className="hint">never run</span>}
                    {!j.running && can(lane.kind === 'production' ? 'admin' : 'developer') && (
                      <button className="ghost" disabled={busy === `run-${lane.id}-${j.id}`} onClick={() => runJob(lane, j)}>Run</button>
                    )}
                  </div>
                )) : <div className="hint">No jobs run here yet. {can('admin') && <Link to={`/p/${projectId}/jobs/new?env=${lane.id}`}>Add a job</Link>}</div>}
              </div>
              <div className="dl-actions">
                <button className="ghost" onClick={() => browse(lane)}>Browse {lane.name}</button>
              </div>
            </section>
          )
        })}
      </div>
      {data && !data.github && !!envLanes.length && <p className="hint">Pull requests show here once the project's origin is a GitHub repository and a GitHub token is saved.</p>}
    </>
  )
}
