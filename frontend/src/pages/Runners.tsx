import { useEffect, useState } from 'react'
import { api } from '../api'
import { useSession } from '../components/auth'
import { ServerSection } from '../components/ServerSettings'
import { Empty, ErrorBox, fmtTime, useApi, Pending } from '../components/common'

interface Runner {
  id: number
  name: string
  kind: 'embedded' | 'remote'
  pools: string[]
  host: string | null
  capacity: number
  running: number
  started_at: string | null
  last_seen: string
  disabled: boolean
  online: boolean
}
interface RunnersInfo {
  runners: Runner[]
  pools: { pool: string; queued: number; claimed: number; runners_online: number; kinds?: string[] }[]
  enforce_env_pools?: boolean
  default_pool?: string
  this_instance: string
  scheduler: string | null
  backups: { schedule: string | null; next_at: string | null; dir: string; keep: number; database: string; status: BackupStatus }
}
interface BackupStatus { last_success_at: string | null; age_hours: number | null; healthy: boolean; warnings: string[]; includes_workspaces: boolean }
interface Backup {
  id: number; file: string; kind: string; bytes: number | null; status: string; error: string | null; started_by: string | null
  created_at: string; available: boolean; verify_status: string | null; verify_detail: string | null; upload_status: string | null
}

const size = (n: number | null) => (n == null ? '–' : n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} kB`)

export default function Runners() {
  const { me, can } = useSession()
  const admin = can('admin') && me.auth_enabled
  const { data, error, reload } = useApi<RunnersInfo>(can('admin') ? '/api/runners' : null)
  const { data: backups, reload: reloadBackups } = useApi<Backup[]>(can('admin') ? '/api/backups' : null)
  const [err, setErr] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  useEffect(() => {
    const t = setInterval(reload, 5000)
    return () => clearInterval(t)
  }, [reload])
  if (!can('admin')) return <Empty>Only admins can see runners and backups.</Empty>
  if (!data) return <Pending error={error} />
  const act = async (fn: () => Promise<unknown>) => {
    setErr(null)
    try {
      await fn()
      reload()
      reloadBackups()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  return (
    <>
      <div className="page-head">
        <div>
          <h1>Runners and backups</h1>
          <div className="sub">Where dbt runs execute, and copies of Eltmo's own database.</div>
        </div>
      </div>
      <ErrorBox error={err} />

      <div className="hint" style={{ marginBottom: 8 }}>
        {data.enforce_env_pools
          ? <>Pool enforcement is <b>on</b>: staging and production need their own pool, pools aren't shared between kinds of environment, and a run is refused when its pool has no runner online. IDE runs use pool <span className="mono">{data.default_pool}</span>.</>
          : <>Pool enforcement is off. Set <span className="mono">ELTMO_ENFORCE_ENV_POOLS=on</span> to keep dev, stage and prod on separate runner VMs (docs/environment-isolation.md).</>}
      </div>
      <div className="grid g3" style={{ marginBottom: 16 }}>
        {data.pools.map((p) => (
          <div key={p.pool} className="panel stat">
            <div className="v">{p.claimed} running · {p.queued} waiting</div>
            <div className="l">
              Pool <span className="mono">{p.pool}</span>{p.kinds?.length ? <> ({p.kinds.join(', ')})</> : null} · {p.runners_online
                ? `${p.runners_online} runner${p.runners_online === 1 ? '' : 's'} online`
                : <span className="badge b-bad">no runner online</span>}
            </div>
          </div>
        ))}
      </div>

      <div className="panel" style={{ marginBottom: 16 }}>
        <h2>Runners</h2>
        <div className="hint" style={{ marginBottom: 8 }}>
          Each Eltmo server runs dbt for the <span className="mono">default</span> pool itself. Give an environment its own pool
          (for example <span className="mono">prod</span>) and start a runner for it where that warehouse is reachable:
          <span className="mono"> python -m app.worker --pools prod</span>. See docs/runners.md.
        </div>
        <table>
          <thead><tr><th>Runner</th><th>Pools</th><th>Status</th><th>Busy</th><th>Last heartbeat</th><th /></tr></thead>
          <tbody>
            {data.runners.map((r) => (
              <tr key={r.id} style={{ opacity: r.online ? 1 : 0.55 }}>
                <td>
                  <b className="mono">{r.name}</b> {r.name === data.this_instance && <span className="badge">this server</span>}
                  {data.scheduler === r.name && <span className="badge b-accent" title="Runs the scheduler, backups and clean-up">leader</span>}
                  <div className="hint">{r.kind === 'embedded' ? 'Eltmo server' : 'Separate runner'}{r.host ? ` on ${r.host}` : ''}</div>
                </td>
                <td>{r.pools.length ? r.pools.map((p) => <span key={p} className="badge mono" style={{ marginRight: 4 }}>{p}</span>) : <span className="hint">none (web only)</span>}</td>
                <td>{r.disabled ? <span className="badge b-warn">disabled</span> : r.online ? <span className="badge b-ok">online</span> : <span className="badge">offline</span>}</td>
                <td>{r.running} of {r.capacity}</td>
                <td>{fmtTime(r.last_seen)}</td>
                <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                  {admin && r.kind === 'remote' && <button className="ghost" onClick={() => act(() => api.patch(`/api/runners/${r.id}`, { disabled: !r.disabled }))}>{r.disabled ? 'Enable' : 'Disable'}</button>}
                  {admin && !r.online && <button className="ghost" onClick={() => window.confirm(`Remove the runner ${r.name}?`) && act(() => api.del(`/api/runners/${r.id}`))}>Remove</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel">
        <div className="spread">
          <div>
            <h2>Backups of the app database</h2>
            <div className="hint">
              {data.backups.database} · {data.backups.schedule ? <>automatic on <span className="mono">{data.backups.schedule}</span> (UTC), next {fmtTime(data.backups.next_at)}</> : 'automatic backups are off'}
              {' · '}keeps the newest {data.backups.keep} · in <span className="mono">{data.backups.dir}</span>
            </div>
          </div>
          {admin && <button className="primary" disabled={busy} onClick={async () => { setBusy(true); await act(() => api.post('/api/backups')); setBusy(false) }}>{busy ? 'Backing up…' : 'Back up now'}</button>}
        </div>
        {data.backups.status.warnings.length > 0 && (
          <div className={data.backups.status.healthy ? 'notice' : 'notice warn'} style={{ marginTop: 8 }}>
            {data.backups.status.warnings.map((w) => <div key={w}>{w}</div>)}
          </div>
        )}
        {backups && !backups.length ? <div className="hint" style={{ marginTop: 8 }}>No backups yet.</div> : (
          <table style={{ marginTop: 8 }}>
            <thead><tr><th>Taken</th><th>File</th><th>Size</th><th>Restore check</th><th>Copied off server</th><th>By</th><th /></tr></thead>
            <tbody>
              {backups?.map((b) => (
                <tr key={b.id}>
                  <td>{fmtTime(b.created_at)}</td>
                  <td className="mono">{b.status === 'success' ? b.file : <span className="badge b-bad" title={b.error ?? ''}>failed: {b.error}</span>}</td>
                  <td>{size(b.bytes)}</td>
                  <td>{b.verify_status === 'ok' ? <span className="badge b-ok" title={b.verify_detail ?? ''}>passed</span>
                    : b.verify_status === 'failed' ? <span className="badge b-bad" title={b.verify_detail ?? ''}>failed</span> : '–'}</td>
                  <td>{!b.upload_status ? '–' : b.upload_status === 'ok' ? <span className="badge b-ok">yes</span> : <span className="badge b-bad" title={b.upload_status}>failed</span>}</td>
                  <td>{b.started_by === 'schedule' ? 'schedule' : b.started_by ?? '–'}</td>
                  <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                    {b.available && <button className="ghost" onClick={() => act(() => api.post(`/api/backups/${b.id}/verify`))}>Check now</button>}
                    {b.available && <a href={`/api/backups/${b.id}/download`}>Download</a>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="hint" style={{ marginTop: 10 }}>
          To restore, stop every Eltmo server and runner, then run <span className="mono">python -m app.backup restore &lt;file&gt;</span>
          (the runbook is docs/disaster-recovery.md).
          Keep a copy of <span className="mono">secret.key</span> (or ELTMO_SECRET_KEY) with your backups: stored secrets can't be read without it.
        </p>
      </div>
      <div style={{ marginTop: 16, maxWidth: 640 }}><ServerSection id="backups" onSaved={reload} /></div>
    </>
  )
}
