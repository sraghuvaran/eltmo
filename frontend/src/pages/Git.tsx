import { useEffect, useState } from 'react'
import { Link, useOutletContext, useParams } from 'react-router-dom'
import { api, qs, type Impact, type Project } from '../api'
import { ImpactView } from '../components/impact'
import Icon from '../components/Icon'
import { Empty, ErrorBox, fmtTime, useApi, Pending } from '../components/common'
import { Branches, ConflictResolver, NewPullRequest, Promote, PullRequests } from '../components/gitflow'
import { ActionBar } from '../components/ui'
import { ifConfirmed } from '../components/confirm'
import { safeUrl } from '../components/safeUrl'

interface GitStatus {
  is_repo: boolean
  root?: string
  branch?: string
  remote?: string | null
  upstream?: string | null
  ahead?: number
  behind?: number
  files?: { path: string; project_path: string | null; status: string }[]
  log?: { sha: string; subject: string; author: string; date: string }[]
  github?: { owner: string; repo: string } | null
  has_token?: boolean
  operation?: 'merge' | 'rebase' | null
  conflicts?: string[]
  stash_count?: number
}
interface Stash { index: number; message: string; date: string }
type Tab = 'changes' | 'pulls' | 'branches' | 'promote'
interface Branches { current: string; local: string[]; remote_only: string[] }

const STATUS_BADGE: Record<string, string> = { added: 'b-ok', modified: 'b-warn', deleted: 'b-bad', renamed: 'b-info', conflict: 'b-bad' }

function Diff({ text }: { text: string }) {
  return (
    <div className="diff">
      {text.split('\n').filter((l) => !l.startsWith('diff --git') && !l.startsWith('index ')).map((l, i) => (
        <div key={i} className={l.startsWith('@@') ? 'hunk' : l.startsWith('+') && !l.startsWith('+++') ? 'add' : l.startsWith('-') && !l.startsWith('---') ? 'del' : ''}>{l || ' '}</div>
      ))}
    </div>
  )
}

export default function Git() {
  const ro = !!useOutletContext<{ project?: Project }>()?.project?.read_only  // a Staging/QA/Production checkout: look, don't change
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}/git`
  const { data: st, reload, error } = useApi<GitStatus>(`${base}/status`)
  const { data: br, reload: reloadBranches } = useApi<Branches>(st?.is_repo ? `${base}/branches` : null, [st?.branch])
  const [selected, setSelected] = useState<string | null>(null)
  const [diff, setDiff] = useState<string>('')
  const [message, setMessage] = useState('')
  const [newBranch, setNewBranch] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [note, setNote] = useState<{ ok: boolean; text: string; link?: string } | null>(null)
  const [tab, setTab] = useState<Tab>('changes')
  const [prNumber, setPrNumber] = useState<number | null>(null)
  const [newPr, setNewPr] = useState(false)
  const [conflictFile, setConflictFile] = useState<string | null>(null)
  const [syncBase, setSyncBase] = useState('')
  const [strategy, setStrategy] = useState<'merge' | 'rebase'>('merge')
  const [stashMsg, setStashMsg] = useState('')
  const { data: stashes, reload: reloadStashes } = useApi<Stash[]>(st?.is_repo && (st.stash_count ?? 0) > 0 ? `${base}/stash` : null, [st?.stash_count])
  const { data: cmp, reload: reloadCmp } = useApi<{ ahead: number; behind: number }>(st?.is_repo && syncBase ? `${base}/compare${qs({ base: syncBase })}` : null, [st?.branch, st?.log?.[0]?.sha])
  const [impact, setImpact] = useState<Impact | null>(null)
  const [impactBusy, setImpactBusy] = useState(false)
  const [impactErr, setImpactErr] = useState<string | null>(null)
  const checkImpact = async () => {
    setImpactBusy(true)
    setImpactErr(null)
    try {
      setImpact(await api.post<Impact>(`/api/projects/${projectId}/impact`))
    } catch (e) {
      setImpactErr((e as Error).message)
    } finally {
      setImpactBusy(false)
    }
  }

  useEffect(() => {
    if (!selected) return setDiff('')
    api.get<{ diff: string }>(`${base}/diff${qs({ path: selected })}`).then((d) => setDiff(d.diff)).catch((e) => setDiff(String(e.message)))
  }, [selected, base, st])

  if (error) return <ErrorBox error={error} />
  if (!st) return <Pending error={error} />
  if (!st.is_repo) {
    return (
      <div className="panel empty-state">
        <h2>Not a git repository</h2>
        <p className="sub">Add the project from a GitHub URL on the <Link to="/">Projects</Link> page to work with branches, commits and pull requests.</p>
      </div>
    )
  }

  const act = async (label: string, fn: () => Promise<{ output?: string; url?: string; created?: boolean } | unknown>, success: string) => {
    setBusy(label)
    setNote(null)
    try {
      const r = (await fn()) as { output?: string; url?: string; created?: boolean; ok?: boolean; conflicts?: string[] }
      const conflicted = r?.ok === false && !!r.conflicts?.length
      setNote({ ok: !conflicted, text: conflicted ? (r.output ?? 'Conflicts need resolving.') : success, link: r?.url })
      if (conflicted) setConflictFile(r.conflicts![0])
      reload()
      reloadBranches()
      reloadStashes()
      reloadCmp()
      window.dispatchEvent(new Event('eltmo:git'))  // the top bar's branch picker follows
    } catch (e) {
      setNote({ ok: false, text: (e as Error).message })
    } finally {
      setBusy(null)
    }
  }
  const files = st.files ?? []
  const bases = (br ? [...br.local, ...br.remote_only] : []).filter((b) => b !== st.branch)
  const diverged = !!st.ahead && !!st.behind
  const conflicts = st.conflicts ?? []
  const activeConflict = conflictFile && conflicts.includes(conflictFile) ? conflictFile : conflicts[0]

  return (
    <fieldset disabled={ro} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
      {ro && <div className="notice" style={{ marginBottom: 12 }}>This is a read-only view of an environment's checkout: you can look at its history and branches. Make changes in Development and send them through a pull request.</div>}
      <div className="page-head">
        <div>
          <h1>Git</h1>
          <div className="sub mono">{st.remote ?? 'no remote'}{st.github && <> · <a href={`https://github.com/${st.github.owner}/${st.github.repo}`} target="_blank" rel="noreferrer">GitHub <Icon name="external" size={12} /></a></>}</div>
        </div>
        <ActionBar>
          <button disabled={!!busy} onClick={() => act('fetch', () => api.post(`${base}/fetch`), 'Fetched the latest branches from origin.')}><Icon name="refresh" /> Fetch</button>
          <button disabled={!!busy} onClick={() => act('pull', () => api.post(`${base}/pull`), 'Pulled the latest changes.')}><Icon name="download" /> Pull{st.behind ? ` (${st.behind})` : ''}</button>
          <button disabled={!!busy} onClick={() => act('push', () => api.post(`${base}/push`), `Pushed ${st.branch} to origin.`)}><Icon name="upload" /> Push{st.ahead ? ` (${st.ahead})` : ''}</button>
          {diverged && (
            <button className="danger" disabled={!!busy} title="Replace origin's copy of this branch, but only if nobody else pushed to it since you last fetched"
              onClick={() => ifConfirmed(`Force push ${st.branch}? Origin's copy is replaced with yours. Do this after a rebase.`, () => act('push', () => api.post(`${base}/push`, { force: true }), `Force-pushed ${st.branch}.`))}>
              Force push safely
            </button>
          )}
          {st.github && (
            // commit, pull request and promote live on Deploy: one place for moving code
            <Link className="button primary" to={`/p/${projectId}/deploy`}><Icon name="pr" /> Send for review on Deploy</Link>
          )}
        </ActionBar>
      </div>
      {note && (
        <div className={note.ok ? 'notice' : 'error'} style={{ marginBottom: 12 }}>
          {note.text} {note.link && <a href={safeUrl(note.link)} target="_blank" rel="noreferrer">{note.link}</a>}
        </div>
      )}
      {busy && <p className="sub">Working on {busy}…</p>}

      {st.operation && (
        <div className="panel" style={{ borderColor: 'var(--warn)', marginBottom: 12 }}>
          <div className="spread">
            <div>
              <b>A {st.operation} is waiting on you</b>
              <div className="hint">{conflicts.length ? `${conflicts.length} file${conflicts.length > 1 ? 's' : ''} still conflict${conflicts.length > 1 ? '' : 's'}. Resolve ${conflicts.length > 1 ? 'each' : 'it'}, then continue.` : 'Every conflict is resolved. Continue to finish.'}</div>
            </div>
            <div className="row">
              <button className="primary" disabled={!!busy || conflicts.length > 0} onClick={() => act('continue', () => api.post(`${base}/continue`), `The ${st.operation} is complete.`).then(() => setConflictFile(null))}>Continue {st.operation}</button>
              <button className="danger" disabled={!!busy} onClick={() => ifConfirmed(`Abort the ${st.operation} and put the branch back as it was?`, () => act('abort', () => api.post(`${base}/abort`), `Cancelled the ${st.operation}.`).then(() => setConflictFile(null)))}>Abort</button>
            </div>
          </div>
          {conflicts.length > 0 && (
            <div className="row" style={{ marginTop: 8 }}>
              {conflicts.map((c) => <button key={c} className={activeConflict === c ? 'primary' : ''} onClick={() => setConflictFile(c)}><span className="mono">{c.split('/').slice(-2).join('/')}</span></button>)}
            </div>
          )}
          {activeConflict && (
            <div style={{ marginTop: 12 }}>
              <ConflictResolver base={base} path={activeConflict} onDone={() => { setConflictFile(null); reload() }} />
              <div className="hint">Prefer the editor? Open the file in <Link to={`/p/${projectId}/develop${qs({ file: files.find((f) => f.path === activeConflict)?.project_path ?? '' })}`}>Develop</Link>: conflicts show buttons above the code.</div>
            </div>
          )}
        </div>
      )}

      <div className="tabs">
        {([['changes', 'Changes'], ['pulls', 'Pull requests'], ['branches', 'Branches'], ['promote', 'CI workflow']] as [Tab, string][]).map(([k, label]) => (
          <button key={k} className={tab === k ? 'on' : ''} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>

      {newPr && (
        <NewPullRequest base={base} branch={st.branch!} defaultTitle={st.log?.[0]?.subject ?? st.branch!} onClose={() => setNewPr(false)}
          onCreated={(n) => { setNewPr(false); setPrNumber(n); setTab('pulls'); setNote({ ok: true, text: `Pull request #${n} opened.` }); reload() }} />
      )}
      {tab === 'pulls' && st.github && <PullRequests base={base} onNew={() => setNewPr(true)} selected={prNumber} onSelect={setPrNumber} />}
      {tab === 'pulls' && !st.github && <div className="panel"><Empty>Pull requests need a GitHub remote.</Empty></div>}
      {tab === 'branches' && <Branches base={base} onChanged={() => { reload(); reloadBranches() }} onSwitch={(name) => { setTab('changes'); act('switch', () => api.post(`${base}/switch`, { name }), `Switched to ${name}.`) }} />}
      {tab === 'promote' && st.github && <Promote base={base} onOpenPr={(n) => { setPrNumber(n); setTab('pulls') }} />}
      {tab === 'promote' && !st.github && <div className="panel"><Empty>Promotion works through GitHub pull requests. Add the project from a GitHub URL first.</Empty></div>}

      {tab === 'changes' && <div className="git-grid">
        <div className="stack">
          <div className="panel">
            <h3>Branch</h3>
            <select style={{ width: '100%' }} value={st.branch} disabled={!!busy}
              onChange={(e) => act('switch', () => api.post(`${base}/switch`, { name: e.target.value }), `Switched to ${e.target.value}.`)}>
              <optgroup label="Local">{br?.local.map((b) => <option key={b}>{b}</option>)}</optgroup>
              {!!br?.remote_only.length && <optgroup label="On origin">{br.remote_only.map((b) => <option key={b}>{b}</option>)}</optgroup>}
            </select>
            <div className="hint">
              {st.upstream ? `Tracking ${st.upstream} · ${st.ahead} ahead, ${st.behind} behind` : 'Not pushed yet'}
            </div>
            <div className="row" style={{ marginTop: 12, flexWrap: 'nowrap' }}>
              <input placeholder="feature/my-change" value={newBranch} onChange={(e) => setNewBranch(e.target.value)} style={{ flex: 1, minWidth: 0 }} />
              <button disabled={!newBranch || !!busy} onClick={() => act('branch', () => api.post(`${base}/branch`, { name: newBranch }), `Created and switched to ${newBranch}.`).then(() => setNewBranch(''))}>
                <Icon name="plus" /> New
              </button>
            </div>
            <div className="hint">New branches start from the current one, and uncommitted changes come along. To start new work from the latest code of your first deploy environment, use Start branch on Deploy.</div>
          </div>

          <div className="panel">
            <h3>Stay up to date</h3>
            <select style={{ width: '100%' }} value={syncBase} onChange={(e) => setSyncBase(e.target.value)} disabled={!!st.operation}>
              <option value="">Choose a base branch…</option>
              {bases.map((b) => <option key={b}>{b}</option>)}
            </select>
            {syncBase && cmp && <div className="hint">{cmp.behind ? `${cmp.behind} commit${cmp.behind > 1 ? 's' : ''} behind ${syncBase}` : `Up to date with ${syncBase}`}{cmp.ahead ? ` · ${cmp.ahead} ahead` : ''}</div>}
            <div className="row" style={{ marginTop: 8 }}>
              <div className="seg"><button className={strategy === 'merge' ? 'on' : ''} onClick={() => setStrategy('merge')}>Merge</button><button className={strategy === 'rebase' ? 'on' : ''} onClick={() => setStrategy('rebase')}>Rebase</button></div>
              <button disabled={!syncBase || !!busy || !!st.operation} onClick={() => act('sync', () => api.post(`${base}/sync`, { base: syncBase, strategy }), `${st.branch} is up to date with ${syncBase}.`)}>
                <Icon name="refresh" /> Sync
              </button>
            </div>
            <div className="hint">{strategy === 'merge' ? 'Merge brings the base branch in as a merge commit.' : 'Rebase replays your commits on top; push with Force push afterwards.'} Conflicts open in a resolver above.</div>
          </div>

          <div className="panel">
            <h3>Stash{st.stash_count ? ` (${st.stash_count})` : ''}</h3>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <input placeholder="Note (optional)" value={stashMsg} onChange={(e) => setStashMsg(e.target.value)} style={{ flex: 1, minWidth: 0 }} />
              <button disabled={!files.length || !!busy || !!st.operation} onClick={() => act('stash', () => api.post(`${base}/stash`, { message: stashMsg }), 'Stashed your changes.').then(() => setStashMsg(''))}>Stash</button>
            </div>
            <div className="hint">Sets uncommitted work aside so you can switch branches or sync.</div>
            {stashes?.map((x) => (
              <div key={x.index} className="spread" style={{ marginTop: 8 }}>
                <span className="ellipsis" title={x.message}>{x.message}</span>
                <div className="row" style={{ flexWrap: 'nowrap' }}>
                  <button disabled={!!busy} onClick={() => act('stash', () => api.post(`${base}/stash/apply`, { index: x.index, drop: true }), 'Restored the stash.')}>Pop</button>
                  <button className="danger" disabled={!!busy} onClick={() => ifConfirmed('Delete this stash? It cannot be recovered.', () => act('stash', () => api.del(`${base}/stash/${x.index}`), 'Dropped the stash.'))}>Drop</button>
                </div>
              </div>
            ))}
          </div>

          <div className="panel">
            <div className="spread"><h3 style={{ margin: 0 }}>Changes ({files.length})</h3>
              {files.length > 0 && !st.operation && <button className="danger" disabled={!!busy} onClick={() => ifConfirmed(`Discard ALL ${files.length} uncommitted change${files.length > 1 ? 's' : ''}, including new files? This cannot be undone.`, () => act('discard', () => api.post(`${base}/discard-all`), 'Discarded all uncommitted changes.').then(() => setSelected(null)))}>Discard all</button>}
            </div>
            {files.length === 0 ? <p className="sub">No uncommitted changes.</p> : (
              <div style={{ marginTop: 8 }}>
                {files.map((f) => (
                  <div key={f.path} className={`spread filerow ${selected === f.path ? 'on' : ''}`} onClick={() => setSelected(f.path)}>
                    <span className="mono ellipsis" title={f.path}>{f.path}</span>
                    <span className={`badge ${STATUS_BADGE[f.status] ?? ''}`}>{f.status}</span>
                  </div>
                ))}
              </div>
            )}
            {files.length > 0 && (
              <>
                <textarea rows={3} style={{ width: '100%', marginTop: 12 }} placeholder="Describe your change" value={message} onChange={(e) => setMessage(e.target.value)} />
                <button className="primary" style={{ width: '100%', marginTop: 8, justifyContent: 'center' }} disabled={!message.trim() || !!busy}
                  onClick={() => act('commit', () => api.post(`${base}/commit`, { message }), 'Committed. Push to share it.').then(() => { setMessage(''); setSelected(null) })}>
                  <Icon name="check" /> Commit {files.length} file{files.length > 1 ? 's' : ''} to {st.branch}
                </button>
              </>
            )}
          </div>
        </div>

        <div className="stack" style={{ minWidth: 0 }}>
          {selected ? (
            <div className="panel">
              <div className="spread" style={{ marginBottom: 8 }}>
                <b className="mono">{selected}</b>
                <div className="row">
                  {files.find((f) => f.path === selected)?.project_path && (
                    <Link to={`/p/${projectId}/develop${qs({ file: files.find((f) => f.path === selected)!.project_path! })}`}>Open in editor</Link>
                  )}
                  <button className="danger" onClick={() => {
                    ifConfirmed(`Discard your changes to ${selected}? This cannot be undone.`, () =>
                      act('discard', () => api.post(`${base}/discard`, { path: selected }), `Discarded changes to ${selected}.`).then(() => setSelected(null)), 'Discard')
                  }}>Discard</button>
                </div>
              </div>
              <Diff text={diff} />
            </div>
          ) : (
            <div className="panel">
              <h2>History</h2>
              {st.log?.length ? (
                <table><tbody>
                  {st.log.map((c) => (
                    <tr key={c.sha}><td className="mono sub" style={{ whiteSpace: 'nowrap' }}>{c.sha}</td><td>{c.subject}</td><td className="sub" style={{ whiteSpace: 'nowrap' }}>{c.author}</td><td className="sub" style={{ whiteSpace: 'nowrap' }}>{fmtTime(c.date)}</td></tr>
                  ))}
                </tbody></table>
              ) : <Empty>No commits yet.</Empty>}
            </div>
          )}
          <div className="panel">
            <div className="spread">
              <div>
                <h3 style={{ margin: 0 }}>Impact of my changes</h3>
                <div className="hint">Everything on this branch, saved or committed, against the last production deploy.</div>
              </div>
              <button disabled={impactBusy} onClick={checkImpact}><Icon name="graph" /> {impactBusy ? 'Checking…' : impact ? 'Check again' : 'Check impact'}</button>
            </div>
            <ErrorBox error={impactErr} />
            {impact && <div style={{ marginTop: 12 }}>
              {impact.compared_with && <p className="sub" style={{ marginTop: 0 }}>Compared with {impact.compared_with}.</p>}
              <ImpactView projectId={projectId!} impact={impact} />
            </div>}
          </div>
          {st.github && !st.has_token && (
            <p className="hint">Tip: ask an admin to connect GitHub in <Link to={`/p/${projectId}/settings`}>Settings</Link> (a deploy key for push and pull, a GitHub App for pull requests), so nobody needs a personal token.</p>
          )}
        </div>
      </div>}
    </fieldset>
  )
}
