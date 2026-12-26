import { Link } from 'react-router-dom'
import { api } from '../api'
import { ErrorBox, fmtTime, useApi } from './common'
import Markdown from './Markdown'
import Icon from './Icon'
import UpgradeButton, { type Updater } from './UpgradeButton'

interface Entry { version: string; date: string | null; flags: string[]; notes: string }
interface Upgrade {
  version: string; commit: string | null; previous_version: string | null; upgraded_at: string | null
  schema: { current: number; latest: number; pending: number; applied: { number: number; name: string; applied_at: string; app_version: string | null; compatible: boolean }[] }
  latest: { disabled?: boolean; error?: string; version?: string; url?: string; notes?: string; published_at?: string }
  update_available: boolean
  updater: Updater | null
  active: { jobs: number; runs: number } | null
  changelog: Entry[]
  pre_upgrade_backup: { file: string; created_at: string; bytes: number | null; verify_status?: string | null; available: boolean } | null
  last_backup_at: string | null
  backup_guard: boolean
  database: string
  locked_environment: string | null
  runners: { name: string; version: string | null; behind: boolean }[]
  runners_behind: string[]
}

const FLAG: Record<string, string> = { 'needs-migration': 'changes the database', breaking: 'breaking' }

/** Eltmo's own version: what is running, what is newer, what changed, and whether there is a backup to go back to. */
export default function UpgradePanel() {
  const { data, error, reload } = useApi<Upgrade>('/api/upgrade')
  if (error && !data) return <ErrorBox error={error} />
  if (!data) return null
  const l = data.latest
  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <div className="spread">
        <h3 style={{ margin: 0 }}>Eltmo <span className="mono">{data.version}</span>
          {data.commit && <span className="sub mono"> · {data.commit.slice(0, 8)}</span>}
        </h3>
        {!data.updater && <button className="ghost" onClick={async () => { try { await api.get('/api/upgrade?refresh=true') } catch { /* shown by reload */ } reload() }}><Icon name="refresh" size={14} /> Check again</button>}
      </div>
      <div className="sub" style={{ marginTop: 4 }}>
        {data.previous_version ? <>Upgraded from {data.previous_version} {data.upgraded_at ? fmtTime(data.upgraded_at) : ''}. </> : null}
        {data.locked_environment ? <>This install serves {data.locked_environment} only: upgrade each install separately. </> : null}
        Database: {data.database}, schema {data.schema.current} of {data.schema.latest}
        {data.schema.pending > 0 && <span className="badge b-warn"> {data.schema.pending} pending</span>}.
      </div>

      {data.updater && <UpgradeButton updater={data.updater} version={data.version} active={data.active} />}
      {!data.updater && data.update_available && l.version && (
        <div className="notice" style={{ marginTop: 10 }}>
          <b>{l.version}</b> is available{l.published_at ? ` (published ${fmtTime(l.published_at)})` : ''}.
          {l.url && <> <a href={l.url} target="_blank" rel="noreferrer">Release notes</a>.</>}
          {' '}This install has no updater, so it is upgraded where it is hosted: see Upgrading and rolling back in docs/install.md.
          {l.notes && <details style={{ marginTop: 6 }}><summary className="sub">What changed</summary><Markdown text={l.notes} /></details>}
        </div>
      )}
      {!data.updater && !data.update_available && l.version && <div className="sub" style={{ marginTop: 8 }}>You are on the latest release ({l.version}).</div>}
      {!data.updater && l.disabled && <div className="sub" style={{ marginTop: 8 }}>The update check is off (ELTMO_UPDATE_CHECK).</div>}
      {!data.updater && l.error && <div className="sub" style={{ marginTop: 8 }}>Latest release unknown: {l.error}</div>}

      {data.runners_behind.length > 0 && (
        <div className="warn-box" style={{ marginTop: 10 }}>
          Not on {data.version}: {data.runners_behind.join(', ')}. Runners on other servers are upgraded there, after the web app, so that all run the same code.
        </div>
      )}

      <h4 style={{ marginBottom: 4 }}>Safety net</h4>
      <div className="sub">
        {data.pre_upgrade_backup ? (
          <>Backup taken before the last upgrade: <span className="mono">{data.pre_upgrade_backup.file}</span>, {fmtTime(data.pre_upgrade_backup.created_at)}
            {data.pre_upgrade_backup.verify_status === 'ok' && ' (checked)'}{!data.pre_upgrade_backup.available && ' (file no longer on this server)'}.</>
        ) : <>No upgrade has needed a backup yet.</>}
        {' '}{data.backup_guard ? 'Every upgrade that changes the database takes and checks a backup first, and stops if it cannot.' : <b>Backups before upgrades are switched off (ELTMO_UPGRADE_BACKUP).</b>}
        {' '}Last scheduled backup: {data.last_backup_at ? fmtTime(data.last_backup_at) : 'none'}. <Link to="/runners">Backups and runners</Link>.
      </div>

      <h4 style={{ marginBottom: 4 }}>Release notes</h4>
      {data.changelog.length === 0 && <div className="sub">No changelog is bundled with this build.</div>}
      {data.changelog.slice(0, 5).map((e, i) => (
        <details key={e.version} open={i === 0} style={{ marginBottom: 6 }}>
          <summary><b className="mono">{e.version}</b> <span className="sub">{e.date}</span>
            {e.flags.map((f) => <span key={f} className={`badge ${f === 'breaking' ? 'b-bad' : 'b-warn'}`} style={{ marginLeft: 6 }}>{FLAG[f] ?? f}</span>)}
          </summary>
          <Markdown text={e.notes} />
        </details>
      ))}
      <details>
        <summary className="sub">Database history ({data.schema.applied.length})</summary>
        <table>
          <thead><tr><th>#</th><th>Change</th><th>By version</th><th>Applied</th><th>Older versions can run on it</th></tr></thead>
          <tbody>{data.schema.applied.map((m) => (
            <tr key={m.number}><td>{m.number}</td><td>{m.name}</td><td className="mono">{m.app_version ?? '–'}</td>
              <td>{fmtTime(m.applied_at)}</td><td>{m.compatible ? 'yes' : 'no: roll back by restoring the backup'}</td></tr>
          ))}</tbody>
        </table>
      </details>
    </div>
  )
}
