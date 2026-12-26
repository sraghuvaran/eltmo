import { useEffect, useRef, useState } from 'react'
import { Link, useOutletContext } from 'react-router-dom'
import { api, type Project } from '../api'
import { useSession } from './auth'
import Combobox from './Combobox'
import { ErrorBox } from './common'
import { opts, ownerOptions, usePickLists } from './pickLists'

export interface BulkItem { uid: string; columns?: Record<string, string> }
export interface BulkFields { owner?: string; steward?: string; team?: string; domain?: string; certification?: string }
interface Result { done: string[]; failed: { unique_id: string; name: string; error: string }[]; files: string[] }

/** Change governance details of many tables at once. In your branch that is written into the YAML files, and dbt reads them
 *  again; everywhere else a data steward's change is kept in the app. ``onFresh`` runs once the pages can show the change. */
export function useBulk(projectId: string, onFresh: () => void) {
  const { can } = useSession()
  const project = useOutletContext<{ project?: Project }>()?.project
  const mode: 'yaml' | 'app' | null = !project ? null : can('developer') && !project.read_only ? 'yaml' : can('steward') ? 'app' : null
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const [result, setResult] = useState<(Result & { reading?: 'on' | 'done' | 'failed'; run?: number }) | null>(null)
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  const base = `/api/projects/${projectId}`

  const save = async (items: BulkItem[], fields: BulkFields = {}): Promise<boolean> => {
    setBusy(true); setErr(null); setResult(null)
    try {
      const res = await api.post<Result>(`${base}/${mode === 'yaml' ? 'catalog/node/governance/bulk' : 'metadata/bulk'}`, { items, ...fields })
      if (mode === 'app' || !res.files.length) {
        setResult(res)
        onFresh()
      } else {
        setResult({ ...res, reading: 'on' })
        void readAgain(res)
      }
      return res.done.length > 0
    } catch (e) {
      setErr((e as Error).message)
      return false
    } finally {
      setBusy(false)
    }
  }
  // the pages show what dbt last read, so have it read the changed files
  const readAgain = async (res: Result) => {
    let run: number | undefined
    try {
      run = (await api.post<{ id: number }>(`${base}/runs/command`, { text: 'parse' })).id
      let status = 'running'
      while (alive.current && ['running', 'queued'].includes(status)) {
        await new Promise((r) => setTimeout(r, 1500))
        status = (await api.get<{ status: string }>(`/api/runs/${run}`)).status
      }
      if (!alive.current) return
      setResult({ ...res, reading: status === 'success' ? 'done' : 'failed', run })
      if (status === 'success') onFresh()
    } catch {
      if (alive.current) setResult({ ...res, reading: 'failed', run })
    }
  }

  const n = result?.done.length ?? 0
  const message = (
    <>
      <ErrorBox error={err} />
      {result && (
        <div className="notice" style={{ marginBottom: 12 }} role="status">
          {n > 0 && <div>Changed {n} {n === 1 ? 'table' : 'tables'}{mode === 'yaml' && result.files.length > 0 ? <> in {result.files.length === 1 ? <span className="mono">{result.files[0]}</span> : `${result.files.length} files`}. Commit it from the <Link to={`/p/${projectId}/git`}>Git page</Link> so it reaches the team.</> : '. Saved in the app and live in every environment.'}</div>}
          {result.reading === 'on' && <div className="sub">dbt is reading the change…</div>}
          {result.reading === 'done' && <div className="sub">dbt has read the change.</div>}
          {result.reading === 'failed' && <div>The change is saved, but dbt could not read the project. {result.run ? <Link to={`/p/${projectId}/runs/${result.run}`}>See why</Link> : 'Run parse in Develop to try again.'}</div>}
          {result.failed.length > 0 && <div><b>{result.failed.length} not changed:</b>{result.failed.map((f) => <div key={f.unique_id}><span className="mono">{f.name}</span>: {f.error}</div>)}</div>}
        </div>
      )}
    </>
  )
  return { mode, busy, save, message }
}

/** What to change on the ticked tables. An empty field is left as it is on each of them. */
export function BulkBar({ projectId, count, bulk, onApply, onClear }: { projectId: string; count: number; bulk: ReturnType<typeof useBulk>; onApply: (fields: BulkFields) => Promise<boolean>; onClear: () => void }) {
  const picks = usePickLists(projectId)
  const { canProject } = useSession()
  const [f, setF] = useState<BulkFields>({})
  if (!count || !bulk.mode) return null
  const set = (k: keyof BulkFields) => (v: string) => setF((old) => ({ ...old, [k]: v }))
  const fields = Object.fromEntries(Object.entries(f).filter(([, v]) => v?.trim())) as BulkFields
  return (
    <div className="panel bulk-bar" role="group" aria-label="Change the ticked tables">
      <b>{count} ticked</b>
      <Combobox freeText whole ariaLabel="Owner for all" value={f.owner ?? ''} onChange={set('owner')} options={ownerOptions(picks)} placeholder="Owner: keep" />
      <Combobox freeText whole ariaLabel="Data steward for all" value={f.steward ?? ''} onChange={set('steward')} options={ownerOptions(picks)} placeholder="Steward: keep" />
      <Combobox freeText whole ariaLabel="Team for all" value={f.team ?? ''} onChange={set('team')} options={opts(picks?.teams)} placeholder="Team: keep" />
      <Combobox freeText whole ariaLabel="Domain for all" value={f.domain ?? ''} onChange={set('domain')} options={opts(picks?.domains)} placeholder="Domain: keep" />
      <select aria-label="Status for all" value={f.certification ?? ''} onChange={(e) => set('certification')(e.target.value)}>
        <option value="">Status: keep</option>
        <option value="draft">Draft</option>
        {(bulk.mode === 'app' || canProject('admin')) && <option value="certified">Certified</option>}
      </select>
      <button className="primary" disabled={bulk.busy || !Object.keys(fields).length} onClick={async () => { if (await onApply(fields)) setF({}) }}>{bulk.busy ? 'Saving…' : `Change ${count}`}</button>
      <button className="ghost" onClick={onClear}>Clear</button>
    </div>
  )
}
