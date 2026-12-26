import { useState } from 'react'
import { api, type Release, type Rollback, type RollbackPull } from '../../api'
import { ErrorBox, fmtTime, Loading, useApi } from '../common'
import { Button } from '../ui'
import Dialog from './Dialog'

type Files = Record<string, { added: string[]; changed: string[]; removed: string[] }>
interface Option { ok: boolean; conflicts: string[]; files: Files; paths: number; notes: string[]; in_the_way?: { id: number; title: string }[] }
interface Plan {
  release: { title: string }
  environment: { name: string; branch: string }
  only: Option
  since: Option | null
  later: { id: number; title: string }[]
  below: { id: number; name: string; state: 'there' | 'gone' | 'unclear' }[]
  above: string[]
}

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
const file = (path: string) => path.split('/').pop()

/** The links to the pull requests of a rollback, and what could not be opened. */
function Pulls({ pull, below }: { pull?: RollbackPull | null; below: RollbackPull[] }) {
  const all = [pull, ...below].filter((p): p is RollbackPull => !!p)
  return (
    <ul className="rb-pulls">
      {all.map((p) => (
        <li key={p.environment}>
          {p.problem ? <span>{p.problem}</span>
            : <a href={p.url ?? '#'} target="_blank" rel="noreferrer">{p.manual ? `Finish the pull request into ${p.environment} on GitHub` : `Pull request #${p.number} into ${p.environment}`}</a>}
        </li>
      ))}
    </ul>
  )
}

/** What the release card says once somebody rolled the release back. */
export function RollbackState({ r }: { r: Rollback }) {
  return (
    <div className="notice" style={{ marginBottom: 10 }}>
      <b>{r.state === 'done' ? 'Rolled back' : r.state === 'returned' ? 'Was rolled back, and has gone out again since' : 'Roll back proposed'}</b>
      <span className="hint"> · {r.by ? `${r.by}, ` : ''}{fmtTime(r.at)}</span>
      {r.reason && <div>{r.reason}</div>}
      {r.state === 'open' && <div>Nothing has changed yet. The code goes back when the pull request is merged.</div>}
      <Pulls pull={r.pull} below={r.below} />
    </div>
  )
}

export default function RollBackDialog({ r, projectId, onClose, onDone }: { r: Release; projectId: string; onClose: () => void; onDone: () => void }) {
  const url = `/api/projects/${projectId}/releases/${r.id}/rollback`
  const { data: plan, error: planError } = useApi<Plan>(url)
  const [picked, setPicked] = useState<'only' | 'since' | null>(null)
  const [below, setBelow] = useState(true)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<{ pull: RollbackPull; below: RollbackPull[] } | null>(null)

  const scope = picked ?? (plan && !plan.only.ok && plan.since?.ok ? 'since' : 'only')
  const option = plan?.[scope]
  const lower = (plan?.below ?? []).filter((e) => e.state === 'there').map((e) => e.name)
  const unclear = (plan?.below ?? []).filter((e) => e.state === 'unclear').map((e) => e.name)
  const nothing = !!plan && !plan.only.ok && !plan.only.conflicts.length

  const open = async () => {
    setBusy(true); setError(null)
    try {
      const res = await api.post<{ data: { pull: RollbackPull; below: RollbackPull[] } }>(url, { scope, below, reason })
      setDone(res.data)
      onDone()
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }

  if (done) {
    return (
      <Dialog title="Roll back" onClose={onClose}>
        <p>Review and merge it like any other pull request. Then run the jobs that build these models.</p>
        <Pulls pull={done.pull} below={done.below} />
        <div className="rb-actions"><Button variant="primary" onClick={onClose}>Done</Button></div>
      </Dialog>
    )
  }
  return (
    <Dialog title={`Roll back ${r.title}`} onClose={onClose}>
      <ErrorBox error={planError ?? error} />
      {!plan && !planError && <Loading />}
      {plan && nothing && <p>{plan.environment.name} no longer has this change, so there is nothing to roll back.</p>}
      {plan && !nothing && (
        <>
          <p>This opens a pull request that undoes {plan.release.title}. {plan.environment.name} changes only when that is merged.</p>
          {(plan.since || !plan.only.ok) && (
            <fieldset className="rb-scope">
              <legend>What to undo</legend>
              <label><input type="radio" name="scope" checked={scope === 'only'} disabled={!plan.only.ok} onChange={() => setPicked('only')} />
                <span>Only this release
                  {plan.only.conflicts.length > 0 && <small>Not possible: {plan.only.in_the_way?.length ? plan.only.in_the_way.map((x) => x.title).join(', ') : 'a later change'} changed the same lines in {plan.only.conflicts.slice(0, 4).map(file).join(', ')}.</small>}
                </span></label>
              {plan.since && <label><input type="radio" name="scope" checked={scope === 'since'} disabled={!plan.since.ok} onChange={() => setPicked('since')} />
                <span>This release and everything after it<small>{plan.later.length ? `Also undoes ${plan.later.slice(0, 4).map((x) => x.title).join(', ')}${plan.later.length > 4 ? ` and ${plan.later.length - 4} more` : ''}.` : `Also undoes what reached ${plan.environment.name} since.`}</small></span></label>}
            </fieldset>
          )}
          {option?.ok && (
            <div className="rb-data">
              <b>The code goes back, the data does not</b>
              <p>{plural(option.paths, 'file')} change{option.paths === 1 ? 's' : ''}. Merging does not run anything, except jobs set to run when the branch changes.</p>
              {option.notes.length > 0 && <ul>{option.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
            </div>
          )}
          {lower.length > 0 && (
            <label className="rb-check"><input type="checkbox" checked={below} onChange={(e) => setBelow(e.target.checked)} />
              <span>Undo it in {lower.join(' and ')} too<small>{below ? 'Opens a second pull request, so the change does not return with the next promotion.' : `It stays in ${lower.join(' and ')}. Eltmo asks before a promotion brings it back, but a merge made on GitHub does not.`}</small></span></label>
          )}
          {unclear.length > 0 && <p className="hint">{unclear.join(' and ')} has newer changes to the same lines, so undo it there by hand if it should not come back.</p>}
          {plan.above.length > 0 && <p className="hint">{plan.above.join(' and ')} also has this change and keeps it until you promote or roll it back there.</p>}
          <label className="rb-why">Why (optional)
            <textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Totals were wrong since Tuesday" />
          </label>
          <div className="rb-actions">
            <Button onClick={onClose}>Cancel</Button>
            <Button variant="primary" disabled={busy || !option?.ok} onClick={open}>{busy ? 'Opening…' : below && lower.length ? 'Open pull requests' : 'Open pull request'}</Button>
          </div>
        </>
      )}
    </Dialog>
  )
}
