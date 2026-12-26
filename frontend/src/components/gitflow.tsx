import { Link } from 'react-router-dom'
import { useEffect, useMemo, useState } from 'react'
import { api, askBringBack, qs } from '../api'
import Icon from './Icon'
import { Empty, ErrorBox, fmtTime, useApi } from './common'
import { safeUrl } from './safeUrl'
import { askConfirm, ifConfirmed } from './confirm'

// ---- merge conflicts -------------------------------------------------------------------------------

export interface Hunk { type: 'conflict'; id: number; ours_label: string; theirs_label: string; ours: string; base: string | null; theirs: string }
export interface TextSeg { type: 'text'; text: string }
export type Seg = Hunk | TextSeg
export type Choice = 'ours' | 'theirs' | 'both' | 'both_reversed' | string | undefined

/** Split text with <<<<<<< ======= >>>>>>> markers into plain text and conflict hunks (same rules as the server). */
export function parseConflicts(text: string): Seg[] {
  const lines = text.split(/(?<=\n)/)
  const out: Seg[] = []
  let buf = ''
  let n = 0
  const mark = (l: string) => /^(<{7}|={7}|>{7}|\|{7})(?: (.*))?$/.exec(l.replace(/\r?\n$/, ''))
  for (let i = 0; i < lines.length; i++) {
    const m = mark(lines[i])
    if (!(m && m[1] === '<'.repeat(7))) { buf += lines[i]; continue }
    const h: Hunk = { type: 'conflict', id: n, ours_label: m[2] || 'current', theirs_label: 'incoming', ours: '', base: null, theirs: '' }
    let part: 'ours' | 'base' | 'theirs' = 'ours'
    let acc = ''
    let j = i + 1
    let closed = false
    for (; j < lines.length; j++) {
      const mm = mark(lines[j])
      if (mm && mm[1] === '|'.repeat(7) && part === 'ours') { h.ours = acc; acc = ''; part = 'base' }
      else if (mm && mm[1] === '='.repeat(7) && part !== 'theirs') { h[part] = acc; acc = ''; part = 'theirs' }
      else if (mm && mm[1] === '>'.repeat(7) && part === 'theirs') { h.theirs = acc; h.theirs_label = mm[2] || 'incoming'; closed = true; break }
      else acc += lines[j]
    }
    if (!closed) { buf += lines[i]; continue }
    if (buf) { out.push({ type: 'text', text: buf }); buf = '' }
    out.push(h)
    n++
    i = j
  }
  if (buf) out.push({ type: 'text', text: buf })
  return out
}

function pick(h: Hunk, c: Choice): string | null {
  if (c === undefined) return null
  if (c === 'ours') return h.ours
  if (c === 'theirs') return h.theirs
  if (c === 'both') return h.ours + h.theirs
  if (c === 'both_reversed') return h.theirs + h.ours
  return c.startsWith('custom:') ? c.slice(7) : null
}

/** The file with every hunk replaced by its choice; hunks without one keep their markers. */
export function assemble(segs: Seg[], choices: Record<number, Choice>): string {
  return segs.map((s) => {
    if (s.type === 'text') return s.text
    const p = pick(s, choices[s.id])
    return p ?? `<<<<<<< ${s.ours_label}\n${s.ours}=======\n${s.theirs}>>>>>>> ${s.theirs_label}\n`
  }).join('')
}

function HunkView({ h, choice, onChoose }: { h: Hunk; choice: Choice; onChoose: (c: Choice) => void }) {
  const [editing, setEditing] = useState(false)
  const done = choice !== undefined
  return (
    <div className="panel" style={{ padding: 10, borderColor: done ? 'var(--ok)' : 'var(--warn)' }}>
      <div className="spread" style={{ marginBottom: 6 }}>
        <b>Conflict {h.id + 1}</b>
        <div className="row">
          <button onClick={() => onChoose('ours')}>Keep {h.ours_label}</button>
          <button onClick={() => onChoose('theirs')}>Keep {h.theirs_label}</button>
          <button onClick={() => onChoose('both')}>Keep both</button>
          <button onClick={() => { setEditing(true); onChoose(`custom:${choice && choice.startsWith('custom:') ? choice.slice(7) : h.ours}`) }}>Edit…</button>
          {done && <button onClick={() => { setEditing(false); onChoose(undefined) }}>Undo</button>}
        </div>
      </div>
      <div className="grid" style={{ gridTemplateColumns: '1fr 1fr', gap: 8 }}>
        <div><div className="hint">{h.ours_label} (current)</div><pre className="diff del" style={{ margin: 0, padding: 8 }}>{h.ours || ' '}</pre></div>
        <div><div className="hint">{h.theirs_label} (incoming)</div><pre className="diff add" style={{ margin: 0, padding: 8 }}>{h.theirs || ' '}</pre></div>
      </div>
      {editing && choice?.startsWith('custom:') && (
        <textarea className="mono" rows={Math.min(14, Math.max(4, choice.slice(7).split('\n').length + 1))} style={{ width: '100%', marginTop: 8 }}
          value={choice.slice(7)} onChange={(e) => onChoose(`custom:${e.target.value}`)} />
      )}
      {done && !editing && <div className="hint">Result: <span className="mono">{(pick(h, choice) ?? '').split('\n')[0] || '(empty)'}{(pick(h, choice) ?? '').includes('\n') && (pick(h, choice) ?? '').trim().includes('\n') ? ' …' : ''}</span></div>}
    </div>
  )
}

/** Resolve one conflicted file hunk by hunk, then mark it resolved (git add). */
export function ConflictResolver({ base, path, onDone }: { base: string; path: string; onDone: () => void }) {
  const { data, error } = useApi<{ kind: string; segments: Seg[]; whole_file: boolean }>(`${base}/conflict${qs({ path })}`)
  const [choices, setChoices] = useState<Record<number, Choice>>({})
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  useEffect(() => setChoices({}), [path])
  const hunks = (data?.segments ?? []).filter((s): s is Hunk => s.type === 'conflict')
  const resolve = async (body: Record<string, unknown>) => {
    setBusy(true)
    setErr(null)
    try { await api.post(`${base}/conflict/resolve`, { path, ...body }); onDone() } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  if (error) return <ErrorBox error={error} />
  if (!data) return null
  const left = hunks.filter((h) => choices[h.id] === undefined).length
  return (
    <div className="stack">
      <div className="spread">
        <div><b className="mono">{path}</b> <span className="badge b-bad">{data.kind}</span></div>
        <div className="row">
          <button disabled={busy} onClick={() => resolve({ side: 'ours' })}>Take current file</button>
          <button disabled={busy} onClick={() => resolve({ side: 'theirs' })}>Take incoming file</button>
        </div>
      </div>
      <ErrorBox error={err} />
      {data.whole_file ? (
        <p className="sub">One side deleted this file. Take the current side to keep what you have, or the incoming side to follow the change.</p>
      ) : (
        <>
          {hunks.map((h) => <HunkView key={h.id} h={h} choice={choices[h.id]} onChoose={(c) => setChoices((x) => ({ ...x, [h.id]: c }))} />)}
          <div className="row">
            <button className="primary" disabled={busy || left > 0} onClick={() => resolve({ content: assemble(data.segments, choices) })}>
              <Icon name="check" /> Mark resolved
            </button>
            <span className="sub">{left ? `${left} conflict${left > 1 ? 's' : ''} left to choose` : 'All conflicts chosen'}</span>
          </div>
        </>
      )}
    </div>
  )
}

/** Banner above the editor in the IDE when the open file has conflict markers: choose per hunk, in place. */
export function ConflictBanner({ projectId, path, content, onChange }: { projectId: string; path: string; content: string; onChange: (text: string) => void }) {
  const segs = useMemo(() => parseConflicts(content), [content])
  const hunks = segs.filter((s): s is Hunk => s.type === 'conflict')
  const [done, setDone] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (!hunks.length && !done) return null
  const choose = (c: Choice, which?: number) => {
    const map: Record<number, Choice> = {}
    hunks.forEach((h) => { if (which === undefined || h.id === which) map[h.id] = c })
    onChange(assemble(segs, map))
  }
  const stage = async () => {
    setErr(null)
    try {
      const st = await api.get<{ files?: { path: string; project_path: string | null }[] }>(`/api/projects/${projectId}/git/status`)
      const f = st.files?.find((x) => x.project_path === path)
      if (!f) throw new Error('This file is not in conflict in git. Save it and commit as usual.')
      await api.put(`/api/projects/${projectId}/files/content`, { path, content })
      await api.post(`/api/projects/${projectId}/git/conflict/resolve`, { path: f.path, content })
      setDone('Marked resolved. Continue the merge from the Git page.')
    } catch (e) { setErr((e as Error).message) }
  }
  return (
    <div className="notice" style={{ margin: 8, background: 'var(--warn-soft)', color: 'var(--warn)' }}>
      {hunks.length ? (
        <>
          <div className="spread">
            <b>{hunks.length} merge conflict{hunks.length > 1 ? 's' : ''} in this file</b>
            <div className="row">
              <button onClick={() => choose('ours')}>All current</button>
              <button onClick={() => choose('theirs')}>All incoming</button>
              <button onClick={() => choose('both')}>All both</button>
            </div>
          </div>
          {hunks.slice(0, 6).map((h) => (
            <div key={h.id} className="spread" style={{ marginTop: 6 }}>
              <span className="mono ellipsis">#{h.id + 1} {h.ours.split('\n')[0] || '(empty)'} ⟷ {h.theirs.split('\n')[0] || '(empty)'}</span>
              <div className="row">
                <button onClick={() => choose('ours', h.id)}>Current</button>
                <button onClick={() => choose('theirs', h.id)}>Incoming</button>
                <button onClick={() => choose('both', h.id)}>Both</button>
              </div>
            </div>
          ))}
          {hunks.length > 6 && <div className="hint">…and {hunks.length - 6} more. Edit the markers by hand or use the buttons above.</div>}
        </>
      ) : (
        <div className="spread">
          <span>{done ?? 'No conflict markers left.'}</span>
          {!done && <button className="primary" onClick={stage}><Icon name="check" /> Save and mark resolved</button>}
        </div>
      )}
      <ErrorBox error={err} />
    </div>
  )
}

// ---- pull requests ---------------------------------------------------------------------------------

interface PrOptions {
  owner: string; repo: string; default_branch: string; merge_methods: string[]; bases: string[]; default_base: string
  environments: { id: number; name: string; kind: string; branch: string }[]; reviewers: string[]
}

/** The New pull request form: title, description, base branch (defaults to the environment's branch), reviewers. */
export function NewPullRequest({ base, branch, defaultTitle, onClose, onCreated }: {
  base: string; branch: string; defaultTitle: string; onClose: () => void; onCreated: (number: number, url: string) => void
}) {
  const { data: opts, error } = useApi<PrOptions>(`${base}/pr-options`)
  const [title, setTitle] = useState(defaultTitle)
  const [body, setBody] = useState('')
  const [target, setTarget] = useState('')
  const [draft, setDraft] = useState(false)
  const [reviewers, setReviewers] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const baseBranch = target || opts?.default_base || ''
  const env = opts?.environments.find((e) => e.branch === baseBranch)
  const submit = async () => {
    setBusy(true)
    setErr(null)
    try {
      const r = await api.post<{ number: number; url: string; reviewer_error?: string }>(`${base}/pull-request`, { title, body, base: baseBranch, draft, reviewers })
      onCreated(r.number, r.url)
    } catch (e) { setErr((e as Error).message) } finally { setBusy(false) }
  }
  return (
    <div className="overlay" onClick={onClose}>
      <div className="palette pr-form" style={{ padding: 20, width: 620 }} onClick={(e) => e.stopPropagation()}>
        <div className="spread"><h2 style={{ margin: 0 }}>New pull request</h2><button onClick={onClose}><Icon name="x" /></button></div>
        <ErrorBox error={error} />
        <div className="stack" style={{ marginTop: 12 }}>
          <div className="row" style={{ flexWrap: 'nowrap' }}>
            <span className="badge b-info mono">{branch}</span> <Icon name="branch" />
            <span>into</span>
            <select value={baseBranch} onChange={(e) => setTarget(e.target.value)} style={{ flex: 1 }}>
              {opts?.bases.map((b) => {
                const e = opts.environments.find((x) => x.branch === b)
                return <option key={b} value={b}>{b}{e ? `  (${e.name})` : ''}{b === opts.default_branch ? ' · default' : ''}</option>
              })}
            </select>
          </div>
          {env && env.kind !== 'development' && <p className="hint" style={{ margin: 0 }}>{baseBranch} deploys to {env.name}. Merging this pull request changes {env.name}.</p>}
          <input placeholder="Title" value={title} onChange={(e) => setTitle(e.target.value)} />
          <textarea rows={6} placeholder="What does this change, and why? What should reviewers check?" value={body} onChange={(e) => setBody(e.target.value)} />
          <div>
            <div className="row">
              {reviewers.map((r) => <span key={r} className="badge b-accent">{r} <a onClick={() => setReviewers(reviewers.filter((x) => x !== r))} style={{ cursor: 'pointer' }}>×</a></span>)}
              <select value="" onChange={(e) => e.target.value && setReviewers([...reviewers, e.target.value])}>
                <option value="">Request reviewers…</option>
                {opts?.reviewers.filter((r) => !reviewers.includes(r)).map((r) => <option key={r}>{r}</option>)}
              </select>
            </div>
          </div>
          <label className="row pr-draft"><input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} /> Open as a draft</label>
          <ErrorBox error={err} />
          <div className="row" style={{ justifyContent: 'flex-end' }}>
            <button onClick={onClose}>Cancel</button>
            <button className="primary" disabled={busy || !title.trim() || !baseBranch} onClick={submit}>{busy ? 'Opening…' : 'Create pull request'}</button>
          </div>
          <p className="hint">Your branch is pushed first if it has new commits. Checks from GitHub Actions in your repository appear on the pull request once it is open.</p>
        </div>
      </div>
    </div>
  )
}

interface PrRow {
  number: number; title: string; state: string; draft: boolean; author: { login: string } | null; head: string; base: string
  updated: string; url: string; reviewers: string[]
}
interface Check { name: string; source: string; status: string; conclusion: string | null; url?: string; summary?: string }
interface PrDetail {
  number: number; title: string; body: string; state: string; draft: boolean; author: { login: string } | null; head: string; base: string; url: string
  commits: number; additions: number; deletions: number; changed_files: number; requested_reviewers: string[]
  reviews: { login: string; state: string; body: string }[]; review_decision: string
  files: { filename: string; status: string; additions: number; deletions: number; patch: string }[]
  checks: { items: Check[]; verdict: string; failing: number; running: number; total: number }
  conversation: { id: number; kind: string; state?: string; author: { login: string } | null; body: string; created: string; path?: string }[]
  merge_state: string; merge_kind: string; merge_text: string; merge_methods: string[]; delete_branch_on_merge: boolean
  environment: { name: string; kind: string } | null; merge_gate: string | null; actions_url: string; required_approvals: number; can_approve: boolean
}

const CHECK_BADGE = (c: Check) => c.status !== 'completed' ? ['b-info', 'running']
  : c.conclusion === 'success' ? ['b-ok', 'passed'] : c.conclusion === 'skipped' || c.conclusion === 'neutral' ? ['', c.conclusion]
    : ['b-bad', c.conclusion ?? 'failed']
const MERGE_BADGE: Record<string, string> = { ready: 'b-ok', blocked: 'b-warn', behind: 'b-warn', conflict: 'b-bad', unknown: '', merged: 'b-accent', closed: 'b-bad' }
const REVIEW_BADGE: Record<string, string> = { APPROVED: 'b-ok', CHANGES_REQUESTED: 'b-bad', COMMENTED: '', DISMISSED: 'b-warn' }

function PatchView({ patch }: { patch: string }) {
  return (
    <div className="diff" style={{ maxHeight: 360 }}>
      {patch.split('\n').map((l, i) => <div key={i} className={l.startsWith('@@') ? 'hunk' : l.startsWith('+') ? 'add' : l.startsWith('-') ? 'del' : ''}>{l || ' '}</div>)}
    </div>
  )
}

function PrDetailView({ base, number, reviewerChoices, onBack, onChanged }: { base: string; number: number; reviewerChoices: string[]; onBack: () => void; onChanged: () => void }) {
  const { data: pr, error, reload } = useApi<PrDetail>(`${base}/pulls/${number}`)
  const [tab, setTab] = useState<'conversation' | 'files' | 'checks'>('conversation')
  const [text, setText] = useState('')
  const [method, setMethod] = useState('')
  const [delBranch, setDelBranch] = useState(true)
  const [openFile, setOpenFile] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [note, setNote] = useState<{ ok: boolean; text: string } | null>(null)
  const act = async (label: string, fn: () => Promise<unknown>, ok: string) => {
    setBusy(label)
    setNote(null)
    try { await fn(); setNote({ ok: true, text: ok }); reload(); onChanged() } catch (e) { setNote({ ok: false, text: (e as Error).message }) } finally { setBusy(null) }
  }
  if (error) return <><button onClick={onBack}>← Back</button><ErrorBox error={error} /></>
  if (!pr) return <p className="sub">Loading…</p>
  const m = method || (pr.merge_methods.includes('squash') ? 'squash' : pr.merge_methods[0])
  const open = pr.state === 'open'
  return (
    <div className="stack">
      <div className="spread">
        <button onClick={onBack}>← All pull requests</button>
        <a href={safeUrl(pr.url)} target="_blank" rel="noreferrer">Open on GitHub <Icon name="external" size={12} /></a>
      </div>
      <div className="panel">
        <h2 style={{ margin: 0 }}>{pr.title} <span className="sub">#{pr.number}</span></h2>
        <div className="row" style={{ marginTop: 6 }}>
          <span className={`badge ${pr.state === 'open' ? 'b-ok' : pr.state === 'merged' ? 'b-accent' : 'b-bad'}`}>{pr.draft ? 'draft' : pr.state}</span>
          <span className="sub">{pr.author?.login} wants to merge <span className="mono">{pr.head}</span> into <span className="mono">{pr.base}</span>{pr.environment && <> ({pr.environment.name})</>}</span>
          <span className="sub">· {pr.commits} commit{pr.commits === 1 ? '' : 's'} · {pr.changed_files} files · <span style={{ color: 'var(--ok)' }}>+{pr.additions}</span> <span style={{ color: 'var(--bad)' }}>−{pr.deletions}</span></span>
        </div>
        <div className="row" style={{ marginTop: 10 }}>
          <span className={`badge ${MERGE_BADGE[pr.merge_kind] ?? ''}`}>{pr.merge_text}</span>
          <span className={`badge ${pr.checks.verdict === 'passing' ? 'b-ok' : pr.checks.verdict === 'failing' ? 'b-bad' : pr.checks.verdict === 'running' ? 'b-info' : ''}`}>
            {pr.checks.total ? `Checks: ${pr.checks.verdict}${pr.checks.failing ? ` (${pr.checks.failing} failing)` : ''}` : 'No checks yet'}
          </span>
          <span className={`badge ${pr.review_decision === 'approved' ? 'b-ok' : pr.review_decision === 'changes_requested' ? 'b-bad' : ''}`}>
            {pr.review_decision === 'approved' ? 'Approved' : pr.review_decision === 'changes_requested' ? 'Changes requested' : 'Awaiting review'}
          </span>
        </div>
      </div>
      {note && <div className={note.ok ? 'notice' : 'error'}>{note.text}</div>}

      {open && (
        <div className="panel">
          <h3>Merge</h3>
          {pr.merge_gate && <p className="hint">{pr.merge_gate}</p>}
          {pr.environment && !pr.merge_gate && pr.environment.kind !== 'development' && <p className="hint">This deploys to {pr.environment.name}: its next job will use the merged code.</p>}
          <div className="row">
            <select value={m} onChange={(e) => setMethod(e.target.value)}>
              {pr.merge_methods.map((x) => <option key={x} value={x}>{{ squash: 'Squash and merge', merge: 'Create a merge commit', rebase: 'Rebase and merge' }[x] ?? x}</option>)}
            </select>
            {!pr.delete_branch_on_merge && <label className="row"><input type="checkbox" checked={delBranch} onChange={(e) => setDelBranch(e.target.checked)} /> Delete branch after merging</label>}
            <button className="primary" disabled={!!busy || !!pr.merge_gate || pr.draft || pr.merge_kind === 'conflict'}
              onClick={() => { ifConfirmed(`Merge #${pr.number} into ${pr.base}${pr.environment ? ` (${pr.environment.name})` : ''}?`, () => act('merge', () => askBringBack((q) => askConfirm(q, 'Send it again'), (again) => api.post(`${base}/pulls/${number}/merge`, { method: m, delete_branch: delBranch, ...again })).then((r) => { if (r === null) throw new Error('Not merged.') }), 'Merged.')) }}>
              <Icon name="check" /> {busy === 'merge' ? 'Merging…' : 'Merge'}
            </button>
            {pr.merge_kind === 'behind' && <button disabled={!!busy} onClick={() => act('update', () => api.post(`${base}/pulls/${number}/update-branch`), 'Asked GitHub to bring the base branch into this one. Checks will re-run.')}>Update branch</button>}
            <button disabled={!!busy} onClick={() => act('close', () => api.post(`${base}/pulls/${number}/state`, { state: 'closed' }), 'Closed.')}>Close</button>
          </div>
          {pr.merge_kind === 'conflict' && <p className="hint">Resolve the conflicts first: on the Changes tab, switch to {pr.head}, then sync with {pr.base}.</p>}
          {pr.required_approvals > 0 && <p className="hint">{pr.base} needs {pr.required_approvals} approving review{pr.required_approvals > 1 ? 's' : ''} from someone other than the author ({pr.reviews.filter((r) => r.state === 'APPROVED' && r.login !== pr.author?.login).length} so far). Merge stays blocked here until it has them.</p>}
          <p className="hint">GitHub branch protection decides whether this can merge: required reviews and checks apply here exactly as on github.com.</p>
        </div>
      )}
      {pr.state === 'closed' && <button disabled={!!busy} onClick={() => act('reopen', () => api.post(`${base}/pulls/${number}/state`, { state: 'open' }), 'Reopened.')}>Reopen</button>}

      <div className="tabs" style={{ marginBottom: 0 }}>
        {(['conversation', 'files', 'checks'] as const).map((t) => (
          <button key={t} className={tab === t ? 'on' : ''} onClick={() => setTab(t)}>
            {t === 'conversation' ? 'Conversation' : t === 'files' ? `Files (${pr.changed_files})` : `Checks (${pr.checks.total})`}
          </button>
        ))}
      </div>

      {tab === 'conversation' && (
        <div className="stack">
          {pr.body && <div className="panel" style={{ whiteSpace: 'pre-wrap' }}>{pr.body}</div>}
          <div className="panel">
            <h3>Reviewers</h3>
            <div className="row">
              {pr.reviews.map((r) => <span key={r.login} className={`badge ${REVIEW_BADGE[r.state] ?? ''}`}>{r.login}: {r.state.toLowerCase().replace('_', ' ')}</span>)}
              {pr.requested_reviewers.filter((r) => !pr.reviews.some((x) => x.login === r)).map((r) => <span key={r} className="badge">{r}: waiting</span>)}
              {!pr.reviews.length && !pr.requested_reviewers.length && <span className="sub">No reviewers yet.</span>}
            </div>
            {open && (
              <div className="row" style={{ marginTop: 8 }}>
                <select value="" onChange={(e) => e.target.value && act('reviewers', () => api.post(`${base}/pulls/${number}/reviewers`, { reviewers: [e.target.value] }), `Requested a review from ${e.target.value}.`)}>
                  <option value="">Request a reviewer…</option>
                  {reviewerChoices.filter((r) => r !== pr.author?.login && !pr.requested_reviewers.includes(r)).map((r) => <option key={r}>{r}</option>)}
                </select>
              </div>
            )}
          </div>
          {pr.conversation.map((c) => (
            <div key={`${c.kind}${c.id}`} className="panel">
              <div className="spread"><b>{c.author?.login}</b><span className="sub">{c.state ? c.state.toLowerCase().replace('_', ' ') + ' · ' : ''}{c.path ? c.path + ' · ' : ''}{fmtTime(c.created)}</span></div>
              <div style={{ whiteSpace: 'pre-wrap', marginTop: 4 }}>{c.body}</div>
            </div>
          ))}
          <div className="panel">
            <textarea rows={3} style={{ width: '100%' }} placeholder="Leave a comment or a review" value={text} onChange={(e) => setText(e.target.value)} />
            {open && !pr.can_approve && <p className="hint">GitHub counts approvals only from a real person. Connect your own GitHub account under Account to approve here, or approve on GitHub from the pull request page.</p>}
            <div className="row" style={{ marginTop: 8, justifyContent: 'flex-end' }}>
              <button disabled={!!busy || !text.trim()} onClick={() => act('comment', () => api.post(`${base}/pulls/${number}/comment`, { body: text }), 'Comment posted.').then(() => setText(''))}>Comment</button>
              {open && <>
                <button disabled={!!busy || !text.trim()} onClick={() => act('changes', () => api.post(`${base}/pulls/${number}/review`, { event: 'request_changes', body: text }), 'Requested changes.').then(() => setText(''))}>Request changes</button>
                <button className="primary" disabled={!!busy || !pr.can_approve} title={pr.can_approve ? '' : 'Connect your own GitHub account in Account to approve (and you cannot approve a pull request opened with your own account)'} onClick={() => act('approve', () => api.post(`${base}/pulls/${number}/review`, { event: 'approve', body: text }), 'Approved.').then(() => setText(''))}>Approve</button>
              </>}
            </div>
          </div>
        </div>
      )}

      {tab === 'files' && (
        <div className="panel">
          {pr.files.map((f) => (
            <div key={f.filename}>
              <div className={`spread filerow ${openFile === f.filename ? 'on' : ''}`} onClick={() => setOpenFile(openFile === f.filename ? null : f.filename)}>
                <span className="mono ellipsis">{f.filename}</span>
                <span className="sub"><span style={{ color: 'var(--ok)' }}>+{f.additions}</span> <span style={{ color: 'var(--bad)' }}>−{f.deletions}</span> <span className="badge">{f.status}</span></span>
              </div>
              {openFile === f.filename && (f.patch ? <PatchView patch={f.patch} /> : <p className="sub">No text diff to show for this file.</p>)}
            </div>
          ))}
        </div>
      )}

      {tab === 'checks' && (
        <div className="panel">
          {pr.checks.items.length === 0 ? (
            <Empty>No checks have run on this commit. Add a GitHub Actions workflow to your repository (see the Promote tab for an example) and its results show up here.</Empty>
          ) : pr.checks.items.map((c, i) => {
            const [cls, label] = CHECK_BADGE(c)
            return (
              <div key={i} className="spread filerow">
                <span><b>{c.name}</b> <span className="sub">{c.source}{c.summary ? ` · ${c.summary}` : ''}</span></span>
                <span className="row"><span className={`badge ${cls}`}>{label}</span>{c.url && <a href={safeUrl(c.url)} target="_blank" rel="noreferrer"><Icon name="external" size={12} /></a>}</span>
              </div>
            )
          })}
          <p className="hint"><a href={safeUrl(pr.actions_url)} target="_blank" rel="noreferrer">See GitHub Actions runs for this branch</a>. Workflows run in your repository; Eltmo only reports what GitHub says.</p>
        </div>
      )}
    </div>
  )
}

export function PullRequests({ base, onNew, selected, onSelect }: { base: string; onNew: () => void; selected: number | null; onSelect: (n: number | null) => void }) {
  const [state, setState] = useState<'open' | 'closed' | 'all'>('open')
  const setSelected = onSelect
  const { data, error, reload, loading } = useApi<{ pulls: PrRow[]; has_more: boolean }>(`${base}/pulls${qs({ state })}`)
  const { data: opts } = useApi<{ reviewers: string[] }>(`${base}/pr-options`)
  if (selected !== null) return <PrDetailView base={base} number={selected} reviewerChoices={opts?.reviewers ?? []} onBack={() => setSelected(null)} onChanged={reload} />
  return (
    <div className="panel">
      <div className="spread" style={{ marginBottom: 8 }}>
        <div className="seg">
          {(['open', 'closed', 'all'] as const).map((s) => <button key={s} className={state === s ? 'on' : ''} onClick={() => setState(s)}>{s}</button>)}
        </div>
        <div className="row"><button onClick={reload} disabled={loading}><Icon name="refresh" /> Refresh</button><button className="primary" onClick={onNew}><Icon name="plus" /> New pull request</button></div>
      </div>
      <ErrorBox error={error} />
      {data && (data.pulls.length === 0 ? <Empty>No {state === 'all' ? '' : state} pull requests.</Empty> : (
        <table>
          <thead><tr><th>#</th><th>Title</th><th>Branches</th><th>Author</th><th>Reviewers</th><th>Updated</th></tr></thead>
          <tbody>
            {data.pulls.map((p) => (
              <tr key={p.number} style={{ cursor: 'pointer' }} onClick={() => setSelected(p.number)}>
                <td className="sub">{p.number}</td>
                <td>{p.title} {p.draft && <span className="badge">draft</span>} {p.state === 'merged' && <span className="badge b-accent">merged</span>} {p.state === 'closed' && <span className="badge b-bad">closed</span>}</td>
                <td className="mono sub">{p.head} → {p.base}</td>
                <td className="sub">{p.author?.login}</td>
                <td className="sub">{p.reviewers.join(', ') || '–'}</td>
                <td className="sub">{fmtTime(p.updated)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
    </div>
  )
}

// ---- branches ----------------------------------------------------------------------------------------

interface BranchRow { name: string; local: boolean; remote: boolean; current: boolean; protected: string | null; merged: boolean; track: string; date: string; author: string; subject: string }

export function Branches({ base, onChanged, onSwitch }: { base: string; onChanged: () => void; onSwitch: (name: string) => void }) {
  const { data, error, reload } = useApi<BranchRow[]>(`${base}/branch-details`)
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null)
  const remove = async (b: BranchRow, remote: boolean, force = false) => {
    setMsg(null)
    try {
      const r = await api.post<{ output: string }>(`${base}/branch/delete`, { name: b.name, local: b.local, remote, force })
      setMsg({ ok: true, text: r.output })
      reload()
      onChanged()
    } catch (e) {
      const text = (e as Error).message
      if (text.includes('never been merged') || text.includes('never merged')) {
        if (await askConfirm(text, 'Delete anyway')) return remove(b, remote, true)
      }
      setMsg({ ok: false, text })
    }
  }
  return (
    <div className="panel">
      <div className="spread"><h3 style={{ margin: 0 }}>Branches</h3><button onClick={reload}><Icon name="refresh" /> Refresh</button></div>
      <ErrorBox error={error} />
      {msg && <div className={msg.ok ? 'notice' : 'error'} style={{ margin: '8px 0' }}>{msg.text}</div>}
      <table>
        <thead><tr><th>Branch</th><th>Last commit</th><th>Where</th><th /></tr></thead>
        <tbody>
          {data?.map((b) => (
            <tr key={b.name}>
              <td><span className="mono">{b.name}</span> {b.current && <span className="badge b-ok">current</span>} {b.protected && <span className="badge b-info" title={b.protected}>protected</span>} {b.merged && <span className="badge b-accent">merged</span>}</td>
              <td className="sub ellipsis" style={{ maxWidth: 300 }} title={b.subject}>{b.subject} · {b.author} · {fmtTime(b.date)}</td>
              <td className="sub">{[b.local && 'local', b.remote && 'origin'].filter(Boolean).join(' + ')}{b.track ? ` · ${b.track}` : ''}</td>
              <td>
                <div className="row" style={{ justifyContent: 'flex-end' }}>
                  {!b.current && <button onClick={() => onSwitch(b.name)}>Switch</button>}
                  {!b.protected && !b.current && b.local && <button className="danger" onClick={() => ifConfirmed(`Delete local branch ${b.name}?`, () => remove(b, false))}>Delete local</button>}
                  {!b.protected && b.remote && <button className="danger" onClick={() => ifConfirmed(`Delete ${b.name} from origin (GitHub)? Open pull requests from it will close.`, () => remove({ ...b, local: b.local && !b.current }, true))}>Delete on origin</button>}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="hint">Environment branches and the default branch are protected from deletion here.</p>
    </div>
  )
}

// ---- CI workflow (promoting lives on the Deploy page) ------------------------------------------------

export function Promote({ base }: { base: string; onOpenPr?: (n: number) => void }) {
  const { data: wf, reload: reloadWf } = useApi<{ yaml: string; path: string }>(`${base}/workflow-template`)
  const [showWf, setShowWf] = useState(false)
  const [wfNote, setWfNote] = useState<{ ok: boolean; text: string } | null>(null)
  const install = async () => {
    setWfNote(null)
    try {
      const r = await api.post<{ path: string }>(`${base}/workflow-template/install`)
      setWfNote({ ok: true, text: `Added ${r.path} to your workspace. Commit and push it like any other change.` })
      reloadWf()
    } catch (e) { setWfNote({ ok: false, text: (e as Error).message }) }
  }
  return (
    <div className="stack">
      <div className="panel">
        <h3 style={{ marginTop: 0 }}>Promoting moved to Deploy</h3>
        <p className="hint" style={{ margin: 0 }}>
          Send work to Staging and promote Staging to Production from the <Link to={`/p/${base.split('/')[3]}/deploy`}>Deploy</Link> page: it shows what each environment has, opens the pull request and merges it.
        </p>
      </div>
      <div className="panel">
        <div className="spread">
          <div>
            <h3 style={{ margin: 0 }}>CI/CD with GitHub Actions</h3>
            <div className="hint">Workflows run in your repository on GitHub. Eltmo shows their results on each pull request and never triggers them itself.</div>
          </div>
          <div className="row">
            <button onClick={() => setShowWf(!showWf)}>{showWf ? 'Hide' : 'Show'} example workflow</button>
            <button onClick={install} title="Writes .github/workflows/dbt-ci.yml into your workspace for you to review and commit">Add to my branch</button>
          </div>
        </div>
        {wfNote && <div className={wfNote.ok ? 'notice' : 'error'} style={{ marginTop: 8 }}>{wfNote.text}</div>}
        {showWf && wf && <pre className="diff" style={{ marginTop: 8, padding: 10 }}>{wf.yaml}</pre>}
      </div>
    </div>
  )
}
