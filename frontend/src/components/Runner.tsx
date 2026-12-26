import { useEffect, useMemo, useRef, useState } from 'react'
import { api, type Failure, type RunSummary } from '../api'
import type { CompletionData } from './dbtComplete'
import { Status, fmtSecs } from './common'
import { FailureBox } from './FailureBox'
import Combobox from './Combobox'

type Entry = { id: number; cmd: string; runId?: number; log: string; failure?: Failure | null; status: 'running' | 'done' | 'failed' | 'cancelled' | 'rejected' }

// name, whether it works on a selection of nodes, what it does
const COMMANDS: { name: string; select: boolean; help: string }[] = [
  { name: 'build', select: true, help: 'Seeds, models, snapshots and tests in order' },
  { name: 'run', select: true, help: 'Build models' },
  { name: 'test', select: true, help: 'Run data tests' },
  { name: 'seed', select: true, help: 'Load CSV files from seeds/' },
  { name: 'snapshot', select: true, help: 'Run snapshots' },
  { name: 'compile', select: true, help: 'Compile SQL without running it' },
  { name: 'deps', select: false, help: 'Install the dbt packages from packages.yml' },
  { name: 'docs generate', select: true, help: 'Refresh the catalog and docs' },
  { name: 'source freshness', select: true, help: 'Check how fresh the sources are' },
  { name: 'ls', select: true, help: 'List the nodes a selection matches' },
  { name: 'retry', select: false, help: 'Re-run what failed in the last run' },
  { name: 'parse', select: false, help: 'Check the project parses' },
  { name: 'debug', select: false, help: 'Test the connection and setup' },
]
type Destination = { branch: string | null; environment: string | null; target: string | null; personal: boolean; note: string | null }
type Scope = 'all' | 'this' | 'up' | 'down' | 'both' | 'pick' | 'custom'
const FULL_REFRESH = new Set(['build', 'run', 'seed'])
const FAIL_FAST = new Set(['build', 'run', 'test', 'seed', 'snapshot'])
const q = (s: string) => (/^[\w.:+*@/,-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`)

/** The one place to run dbt in Develop: pick a command and what to run it on, then Run. Streams output, keeps history. */
export function Runner({ base, canRun, completion, model, fill, onBeforeRun, onFinished }: {
  base: string; canRun: boolean; completion: CompletionData | null; model: string
  fill: { text: string; n: number } | null
  onBeforeRun: () => Promise<void>; onFinished: () => void
}) {
  const [entries, setEntries] = useState<Entry[]>([])
  const [view, setView] = useState<'run' | 'history'>('run')
  const [runs, setRuns] = useState<RunSummary[] | null>(null)
  const [histErr, setHistErr] = useState('')
  const [command, setCommand] = useState('build')
  const [scope, setScope] = useState<Scope>(model ? 'this' : 'all')
  const [picked, setPicked] = useState('')
  const [custom, setCustom] = useState('')
  const [fullRefresh, setFullRefresh] = useState(false)
  const [failFast, setFailFast] = useState(false)
  const [more, setMore] = useState(false)
  const [extra, setExtra] = useState('')
  const [dest, setDest] = useState<Destination | null>(null)
  const next = useRef(1)
  const box = useRef<HTMLDivElement>(null)
  const root = useRef<HTMLDivElement>(null)
  const hist = useRef<HTMLDivElement>(null)
  const stops = useRef(new Map<number, () => void>())
  const active = entries.find((e) => e.status === 'running')
  const activeRef = useRef(active)
  activeRef.current = active
  const viewRef = useRef(view)
  viewRef.current = view

  useEffect(() => { api.get<Destination>(`${base}/runs/destination`).then(setDest).catch(() => setDest(null)) }, [base, entries.length])
  const info = COMMANDS.find((c) => c.name === command) ?? COMMANDS[0]
  // keep "this model" in step with the open file unless the person picked something else
  useEffect(() => { setScope((s) => (s === 'pick' || s === 'custom' ? s : model ? (s === 'all' ? 'this' : s) : 'all')) }, [model])
  useEffect(() => { const el = box.current; if (el) el.scrollTop = el.scrollHeight }, [entries])
  useEffect(() => () => stops.current.forEach((stop) => stop()), [])

  const patch = (id: number, p: Partial<Entry>) => setEntries((es) => es.map((e) => (e.id === id ? { ...e, ...p } : e)))
  const loadHistory = () => api.get<RunSummary[]>(`${base}/runs?scope=mine&limit=100`)
    .then((r) => { setRuns(r.filter((x) => !x.job_run_id && x.source !== 'job')); setHistErr('') })
    .catch((e) => setHistErr((e as Error).message))
  useEffect(() => { if (view === 'history') loadHistory() }, [view])  // eslint-disable-line react-hooks/exhaustive-deps
  // The panel keeps its scroll position between views, so a list opened after a long log could show its middle.
  // Always show the newest run at the top.
  useEffect(() => {
    if (view !== 'history') return
    let p: HTMLElement | null = root.current
    while (p) { p.scrollTop = 0; p = p.parentElement }
    if (hist.current) hist.current.scrollTop = 0
  }, [view, runs])

  const follow = (id: number, runId: number) => {
    const es = new EventSource(`/api/runs/${runId}/stream`)
    let over = false
    let poll: ReturnType<typeof setInterval> | undefined
    const check = () => api.get<{ status: string }>(`/api/runs/${runId}`).then((r) => { if (r.status !== 'running' && r.status !== 'queued') finish() }).catch(() => undefined)
    const wake = () => { if (!document.hidden && !over) check() }
    const stop = () => { over = true; es.close(); if (poll) clearInterval(poll); document.removeEventListener('visibilitychange', wake); stops.current.delete(id) }
    const finish = async () => {
      if (over) return
      stop()
      try {
        const r = await api.get<{ status: string; log?: string; failure?: Failure | null }>(`/api/runs/${runId}`)
        // the saved log is complete even if the live stream dropped part of it
        patch(id, { status: r.status === 'success' ? 'done' : r.status === 'cancelled' ? 'cancelled' : 'failed', failure: r.failure, ...(r.log ? { log: r.log } : {}) })
      } catch { patch(id, { status: 'done' }) }
      onFinished()
      if (viewRef.current === 'history') loadHistory()
    }
    stops.current.set(id, stop)
    es.onmessage = (e) => setEntries((x) => x.map((y) => (y.id === id ? { ...y, log: y.log + JSON.parse(e.data) } : y)))
    es.addEventListener('done', finish)
    // A phone that sleeps, or a proxy that closes a quiet stream, can lose the "done" message: check the status too.
    poll = setInterval(check, 4000)
    document.addEventListener('visibilitychange', wake)
  }

  /** Send a command line to the server (which only accepts dbt commands) and follow the run. */
  const send = async (line: string) => {
    setView('run')
    if (activeRef.current) {
      setEntries((es) => [...es, { id: next.current++, cmd: line, log: 'A command is still running. Wait for it, or cancel it.', status: 'rejected' }])
      return
    }
    const id = next.current++
    setEntries((es) => [...es, { id, cmd: line, log: '', status: 'running' }])
    try {
      await onBeforeRun()
      const r = await api.post<{ id: number }>(`${base}/runs/command`, { text: line })
      patch(id, { runId: r.id })
      follow(id, r.id)
    } catch (e) {
      patch(id, { log: (e as Error).message, status: 'rejected' })
    }
  }

  const selection = scope === 'this' ? model : scope === 'up' ? `+${model}` : scope === 'down' ? `${model}+` : scope === 'both' ? `+${model}+`
    : scope === 'pick' ? picked.trim() : scope === 'custom' ? custom.trim() : ''
  const needsModel = ['this', 'up', 'down', 'both'].includes(scope) && !model
  const missing = info.select && ((scope === 'pick' && !picked.trim()) || (scope === 'custom' && !custom.trim()) || needsModel)
  const line = useMemo(() => {
    const parts = [info.name]
    if (info.select && selection) parts.push('--select', q(selection))
    if (fullRefresh && FULL_REFRESH.has(info.name)) parts.push('--full-refresh')
    if (failFast && FAIL_FAST.has(info.name)) parts.push('--fail-fast')
    if (extra.trim()) parts.push(extra.trim())
    return parts.join(' ')
  }, [info, selection, fullRefresh, failFast, extra])

  // right-click on a file sends its command straight here
  // and the form shows what was sent (command, "Run on", full refresh) instead of its old values
  const mirror = (text: string) => {
    const t = text.trim().split(/\s+/)
    if (!COMMANDS.some((c) => c.name === t[0])) return
    setCommand(t[0])
    const i = t.indexOf('--select')
    const sel = i >= 0 ? (t[i + 1] ?? '').replace(/^['"]|['"]$/g, '') : ''
    setFullRefresh(t.includes('--full-refresh'))
    if (!sel) { setScope('all'); return }
    if (model && sel === model) setScope('this')
    else if (model && sel === `+${model}`) setScope('up')
    else if (model && sel === `${model}+`) setScope('down')
    else if (model && sel === `+${model}+`) setScope('both')
    else if (completion?.models.some((n) => n.name === sel)) { setScope('pick'); setPicked(sel) }
    else { setScope('custom'); setCustom(sel) }
  }
  useEffect(() => { if (fill && canRun) { mirror(fill.text); send(fill.text) } }, [fill?.n])  // eslint-disable-line react-hooks/exhaustive-deps

  const cancel = async () => {
    const a = activeRef.current
    if (a?.runId) { try { await api.post(`/api/runs/${a.runId}/cancel`) } catch { /* it may have just finished */ } }
  }
  /** Bring a past run back: its command, full saved log and failure summary. */
  const openRun = async (run: RunSummary) => {
    setView('run')
    const id = next.current++
    const cmd = run.command.replace(/^dbt\s+/, '')
    const live = run.status === 'running' || run.status === 'queued'
    setEntries((es) => [...es, { id, cmd, runId: run.id, log: '', status: live ? 'running' : 'done' }])
    if (live) { follow(id, run.id); return }
    try {
      const r = await api.get<{ status: string; log?: string; failure?: Failure | null }>(`/api/runs/${run.id}`)
      patch(id, { log: r.log || '(no log saved)', failure: r.failure, status: r.status === 'success' ? 'done' : r.status === 'cancelled' ? 'cancelled' : 'failed' })
    } catch (e) { patch(id, { log: (e as Error).message, status: 'rejected' }) }
  }

  const pickable = (completion?.models ?? []).filter((n) => (command === 'seed' ? n.type === 'seed' : command === 'snapshot' ? n.type === 'snapshot' : true))

  if (!canRun) return <p className="sub">Your role can read this project but not run dbt commands.</p>
  return (
    <div className="runner" ref={root}>
      <div className="runner-form">
        <div className="runner-row">
          <label>Command
            <select value={command} onChange={(e) => setCommand(e.target.value)} title={info.help}>
              {COMMANDS.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
            </select>
          </label>
          {info.select && (
            <label>Run on
              <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
                <option value="all">Whole project</option>
                <option value="this" disabled={!model}>{model ? `This model: ${model}` : 'This model (open a model)'}</option>
                <option value="up" disabled={!model}>{model ? `${model} and everything upstream` : 'Upstream (open a model)'}</option>
                <option value="down" disabled={!model}>{model ? `${model} and everything downstream` : 'Downstream (open a model)'}</option>
                <option value="both" disabled={!model}>{model ? `${model}, upstream and downstream` : 'Up and downstream (open a model)'}</option>
                <option value="pick">Choose a model…</option>
                <option value="custom">Tag, path or other selector…</option>
              </select>
            </label>
          )}
          {info.select && scope === 'pick' && (
            <label>Model
              <Combobox ariaLabel="Model" value={picked} onChange={setPicked} placeholder="Pick a model" emptyText="No models yet. Run parse first."
                options={pickable.map((n) => ({ value: n.name, label: n.name, hint: n.type }))} />
            </label>
          )}
          {info.select && scope === 'custom' && (
            <label>Selector
              <input value={custom} onChange={(e) => setCustom(e.target.value)} placeholder="tag:daily  or  path:models/staging" />
            </label>
          )}
          <div className="runner-actions">
            {active ? <button className="danger" onClick={cancel}>Cancel</button>
              : <button className="primary" disabled={missing} onClick={() => send(line)}>Run</button>}
            <button type="button" className={view === 'history' ? 'on' : ''} onClick={() => setView(view === 'history' ? 'run' : 'history')} title="Every command you ran in this workspace, saved on the server">History</button>
          </div>
        </div>
        {view !== 'history' && (<>
        <div className="runner-row small">
          {FULL_REFRESH.has(info.name) && <label className="chk"><input type="checkbox" checked={fullRefresh} onChange={(e) => setFullRefresh(e.target.checked)} /> full refresh</label>}
          {FAIL_FAST.has(info.name) && <label className="chk"><input type="checkbox" checked={failFast} onChange={(e) => setFailFast(e.target.checked)} /> stop at first failure</label>}
          <button type="button" className="ghost" onClick={() => setMore(!more)}>More options {more ? '▴' : '▾'}</button>
          <span className="hint">{info.help}</span>
        </div>
        {more && (
          <input className="mono" value={extra} onChange={(e) => setExtra(e.target.value)} spellCheck={false}
            placeholder={`Other dbt options, e.g. --vars '{"load_source_data": true}' --target dev --threads 4`} />
        )}
        {dest?.environment ? <div className="hint">Runs on <b>{dest.environment}</b>'s database (branch {dest.branch}){dest.personal ? ', with your own login' : ''}. Recorded in the audit log.</div>
          : <div className="hint">{dest?.note ?? 'Runs on Development.'}</div>}
        <div className="runner-line mono" title="This is what will run">$ dbt {line}</div>
        </>)}
      </div>

      {view === 'history' ? (
        <div className="runner-history" ref={hist}>
          {histErr && <div className="err">{histErr}</div>}
          {!runs ? <div className="hint">Loading…</div> : runs.length === 0 ? <div className="hint">No commands yet.</div> : (
            <table>
              <thead><tr><th>Run</th><th>Command</th><th>Status</th><th>Took</th><th>Started</th><th>Branch</th><th /></tr></thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.id} onClick={() => openRun(r)} title="Open its output">
                    <td>#{r.id}</td>
                    <td className="mono cmdcell">{r.command}</td>
                    <td><Status value={r.status} /></td>
                    <td>{r.elapsed != null ? fmtSecs(r.elapsed) : ''}</td>
                    <td>{new Date(r.started_at.endsWith('Z') || /[+-]\d\d:?\d\d$/.test(r.started_at) ? r.started_at : r.started_at + 'Z').toLocaleString()}</td>
                    <td>{r.git_branch ?? ''}</td>
                    <td><button type="button" disabled={!!active} onClick={(e) => { e.stopPropagation(); send(r.command) }} title="Run this command again">Run again</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      ) : (
        <div className="runner-out mono" ref={box}>
          {entries.length === 0 && <div className="hint">Pick a command and press Run. Output appears here as dbt works. Your earlier runs are under History. Scheduled runs live under Jobs.</div>}
          {entries.map((e) => (
            <div key={e.id} className="runner-entry">
              <div className="runner-cmd">$ dbt {e.cmd.replace(/^dbt\s+/, '')}{e.runId ? <span className="hint"> · Run #{e.runId}</span> : null}</div>
              {e.log && <pre className={'runner-log' + (e.status === 'rejected' || e.status === 'failed' ? ' err' : '')}>{e.log}</pre>}
              {e.status === 'running' && <div className="hint">running…</div>}
              {e.status === 'cancelled' && <div className="hint">cancelled</div>}
              {e.status === 'failed' && e.failure && <div className="runner-failure"><FailureBox failure={e.failure} projectId={base.split('/').pop() ?? ''} runId={e.runId} /></div>}
            </div>
          ))}
          {entries.length > 0 && !active && <button type="button" className="ghost" onClick={() => setEntries([])}>Clear output</button>}
        </div>
      )}
    </div>
  )
}
