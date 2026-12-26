import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { fmtTime } from './common'
import Markdown from './Markdown'
import { Button } from './ui'

interface Note { version: string; date: string | null; flags: string[]; notes: string }
interface Job {
  id: string; by: string; from: string | null; to: string; started_at: string; finished_at: string | null
  step: string; message: string; can_cancel: boolean
  result: 'done' | 'failed' | 'cancelled' | 'refused' | 'rolled_back' | 'broken' | null
  error: string | null; backup: { database: string; files: string } | null
}
export interface Updater {
  alive: boolean; steps: string[]; checked_at: string | null; check_error: string | null
  available: { version: string; notes: Note[]; breaking: boolean } | null
  job: Job | null
  history: Pick<Job, 'from' | 'to' | 'by' | 'started_at' | 'finished_at' | 'result' | 'error'>[]
}

const STEP: Record<string, string> = {
  prepare: 'Get the new version ready', wait: 'Wait for running jobs', backup: 'Back up everything',
  switch: 'Start the new version', check: 'Check that it works', finish: 'Open Eltmo again',
}
const RESULT: Record<string, string> = {
  done: 'Upgraded', failed: 'Not upgraded', refused: 'Not upgraded', cancelled: 'Cancelled',
  rolled_back: 'Went back to the old version', broken: 'Needs attention',
}

/** The Upgrade button, and the progress of an upgrade. It keeps asking while the server is away: Eltmo itself restarts. */
export default function UpgradeButton({ updater: first, version, active }: { updater: Updater; version: string; active: { jobs: number; runs: number } | null }) {
  const [up, setUp] = useState(first)
  const [away, setAway] = useState(false)
  const [asking, setAsking] = useState(false)
  const [accepted, setAccepted] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [waiting, setWaiting] = useState<string | null>(null) // the request the updater has not picked up yet
  const [checking, setChecking] = useState(false)
  const wasRunning = useRef(false)
  const job = up.job
  const running = !!job && !job.finished_at
  const busy = running || !!waiting

  useEffect(() => setUp(first), [first])
  useEffect(() => {
    if (running) wasRunning.current = true
    if (wasRunning.current && job?.result === 'done') window.location.reload() // the page itself has a new version too
  }, [running, job?.result])
  useEffect(() => {
    if (!busy && !checking) return
    const poll = async () => {
      try {
        const next = (await api.get<{ updater: Updater | null }>('/api/upgrade')).updater
        setAway(false)
        if (!next) return
        if (waiting && next.job?.id === waiting) setWaiting(null)
        if (checking && next.checked_at !== up.checked_at) setChecking(false)
        setUp(next)
      } catch {
        setAway(true)
      }
    }
    const timer = setInterval(poll, 2500)
    return () => clearInterval(timer)
  }, [busy, checking, waiting, up.checked_at])

  const run = async (fn: () => Promise<unknown>) => {
    setError(null)
    try { await fn() } catch (e) { setError((e as Error).message) }
  }
  const start = () => run(async () => {
    const res = await api.post<{ id: string }>('/api/upgrade/start', { version: up.available?.version, accept_breaking: accepted })
    setWaiting(res.id)
    setAsking(false)
  })

  const steps = up.steps ?? []
  const at = running ? steps.indexOf(job.step) : -1
  const count = Math.max(active?.jobs ?? 0, active?.runs ?? 0)

  return (
    <div data-testid="upgrade" style={{ marginTop: 12 }}>
      {!up.alive && !busy && <div className="warn-box">The updater on the server has stopped, so Eltmo cannot be upgraded from here. On the server, run <code>sudo systemctl restart eltmo-updater</code>.</div>}
      {error && <div className="error" role="alert" style={{ marginBottom: 8 }}>{error}</div>}

      {busy ? (
        <div className="notice" role="status" aria-live="polite">
          <b>{running ? `Upgrading ${job.from ? `from ${job.from} ` : ''}to ${job.to}` : 'Starting the upgrade'}</b>
          <ol style={{ margin: '8px 0', paddingLeft: 20 }}>
            {steps.map((s, i) => (
              <li key={s} aria-current={i === at ? 'step' : undefined} style={{ fontWeight: i === at ? 600 : 400, opacity: i > at ? 0.6 : 1 }}>
                {STEP[s] ?? s}{i < at ? ' ✓' : ''}
              </li>
            ))}
          </ol>
          <div>{away ? 'Eltmo is restarting. This page picks up again by itself.' : running ? job.message : 'Waiting for the updater.'}</div>
          {running && job.can_cancel && !away && <Button style={{ marginTop: 8 }} onClick={() => run(() => api.post('/api/upgrade/cancel'))}>Cancel the upgrade</Button>}
        </div>
      ) : (
        <>
          {job?.result && job.result !== 'done' && (
            <div className={job.result === 'broken' ? 'error' : 'warn-box'} role="status" style={{ marginBottom: 10 }}>
              <b>{RESULT[job.result]}.</b> {job.error} <span className="sub">{fmtTime(job.finished_at)}</span>
            </div>
          )}
          {up.available ? (
            <div className="notice">
              <div className="spread">
                <span><b>Version {up.available.version}</b> is ready to install. {up.available.breaking && <span className="badge b-bad">changes something you may rely on</span>}</span>
                {!asking && <Button variant="primary" disabled={!up.alive} onClick={() => setAsking(true)}>Upgrade</Button>}
              </div>
              <details open={up.available.breaking || asking} style={{ marginTop: 6 }}>
                <summary className="sub">What changes</summary>
                {up.available.notes.map((n) => <div key={n.version}><b className="mono">{n.version}</b> <span className="sub">{n.date}</span><Markdown text={n.notes} /></div>)}
                {up.available.notes.length === 0 && <div className="sub">This release has no notes.</div>}
              </details>
              {asking && (
                <div style={{ marginTop: 10 }}>
                  <p style={{ margin: '0 0 8px' }}>
                    {count > 0 ? `${count} ${count === 1 ? 'run is' : 'runs are'} in progress and will finish first. Then everybody` : 'Everybody'} can look but not change anything while Eltmo is backed up, and it is away for a moment while the new version starts.
                    If the new version does not work, version {version} comes back by itself.
                  </p>
                  {up.available.breaking && (
                    <label className="row" style={{ marginBottom: 8 }}>
                      <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} /> I have read what changes
                    </label>
                  )}
                  <div className="row">
                    <Button variant="primary" disabled={up.available.breaking && !accepted} onClick={start}>Upgrade to {up.available.version}</Button>
                    <Button onClick={() => setAsking(false)}>Not now</Button>
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="sub">
              {up.check_error ? `Could not look for a newer version: ${up.check_error}` : 'You are on the newest version.'}
              {up.checked_at && ` Checked ${fmtTime(up.checked_at)}.`}{' '}
              <Button size="sm" disabled={checking || !up.alive} onClick={() => run(async () => { await api.post('/api/upgrade/check'); setChecking(true) })}>{checking ? 'Checking…' : 'Check now'}</Button>
            </div>
          )}
        </>
      )}

      {up.history.length > 0 && !busy && (
        <details style={{ marginTop: 8 }}>
          <summary className="sub">Earlier upgrades ({up.history.length})</summary>
          <table>
            <thead><tr><th>When</th><th>Version</th><th>By</th><th>Result</th></tr></thead>
            <tbody>{up.history.map((h) => (
              <tr key={h.started_at}><td>{fmtTime(h.started_at)}</td><td className="mono">{h.from ?? '–'} → {h.to}</td><td>{h.by || '–'}</td>
                <td>{RESULT[h.result ?? ''] ?? h.result}{h.error && h.result !== 'done' ? `: ${h.error}` : ''}</td></tr>
            ))}</tbody>
          </table>
        </details>
      )}
    </div>
  )
}
