// Where profiles.yml comes from, which target each environment and job uses, and an editor for the file.
import { useState } from 'react'
import { api } from '../api'
import { ErrorBox, useApi } from './common'

interface Usage { kind: string; name: string; extra: string; target: string | null; effective: string | null; source: string; valid: boolean }
interface Overview {
  profile: string; profile_source: string; profiles_dir: string; file: string; file_exists: boolean
  source: string; source_reason: string; profiles_in_file: string[]; targets: string[]
  default_target: string | null; warnings: string[]; usage: Usage[]
}
interface Check { ok: boolean; errors: string[]; warnings: string[]; debug: { ran: boolean; ok: boolean | null; output: string } | null }
const KIND: Record<string, string> = { project: 'Developer workspaces', environment: 'Environment', job: 'Job' }

export default function ProfilePanel({ projectId, onChanged, admin = true }: { projectId: string; onChanged?: () => void; admin?: boolean }) {
  const { data, reload, error } = useApi<Overview>(`/api/projects/${projectId}/profile`)
  const [text, setText] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [check, setCheck] = useState<Check | null>(null)
  const [debugTarget, setDebugTarget] = useState('')
  const [busy, setBusy] = useState(false)

  const open = async () => {
    setErr(null)
    setMsg(null)
    setCheck(null)
    setText((await api.get<{ text: string }>(`/api/projects/${projectId}/profile/file`)).text)
  }
  const runCheck = async () => {
    setBusy(true)
    setMsg(null)
    try {
      setCheck(await api.post<Check>(`/api/projects/${projectId}/profile/check`, { text, debug_target: debugTarget || null }))
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  const save = async () => {
    setBusy(true)
    try {
      const r = await api.put<{ moved_secrets: string[]; text: string }>(`/api/projects/${projectId}/profile/file`, { text, debug_target: debugTarget || null })
      setCheck(null)
      setText(r.text)
      setErr(null)
      setMsg(r.moved_secrets.length ? `Saved. Moved ${r.moved_secrets.join(', ')} into the encrypted store.` : 'Saved.')
      reload()
      onChanged?.()
    } catch (e) {
      setErr((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  if (!data) return <ErrorBox error={error} />

  return (
    <div className="panel" style={{ marginBottom: 14 }}>
      <div className="spread">
        <h2 style={{ margin: 0 }}>Profile used by dbt</h2>
        {admin && text === null && <button onClick={open}>Advanced: edit profiles.yml</button>}
      </div>
      <dl className="kv" style={{ marginTop: 10 }}>
        <div style={{ display: 'contents' }}><dt>Profile</dt><dd><b>{data.profile}</b> <span className="hint">(from {data.profile_source})</span></dd></div>
        <div style={{ display: 'contents' }}><dt>File</dt><dd className="mono">{data.file}</dd></div>
        <div style={{ display: 'contents' }}><dt>Comes from</dt><dd>{data.source_reason}</dd></div>
        <div style={{ display: 'contents' }}><dt>Targets</dt><dd className="mono">{data.targets.join(', ') || 'none yet'}{data.default_target && ` (default: ${data.default_target})`}</dd></div>
      </dl>
      {data.warnings.map((w) => <div key={w} className="error" style={{ marginTop: 8 }}>{w}</div>)}
      <h3 style={{ marginTop: 14 }}>Which target each one uses</h3>
      <table className="table">
        <thead><tr><th>What</th><th>Name</th><th>Target</th><th></th></tr></thead>
        <tbody>
          {data.usage.map((u, i) => (
            <tr key={i}>
              <td>{KIND[u.kind] ?? u.kind}</td>
              <td>{u.name}{u.extra && <span className="hint"> · {u.extra}</span>}</td>
              <td className="mono">{u.effective ?? '—'} <span className="hint">{u.source === 'set' ? '' : `(from ${u.source})`}</span></td>
              <td>{!u.valid && <span className="badge b-bad">not in profile</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="hint" style={{ marginTop: 6 }}>Change an environment's target under Environments, a job's under Jobs, and developer workspaces under Settings.</div>
      {text !== null && (
        <div style={{ marginTop: 12 }}>
          <h3>profiles.yml (advanced)</h3>
          <div className="hint">The target forms on this page are the usual way to change a target. Edit the file only for things the forms don't cover. It is checked before saving and refused if the profile or a target is wrong. Passwords and keys are shown as <span className="mono">********</span>; leave them to keep the stored value, or type a new one. Secrets typed in plain text are moved into Eltmo's encrypted store.</div>
          <ErrorBox error={err} />
          {msg && <div className="notice" style={{ margin: '6px 0' }}>{msg}</div>}
          <textarea className="mono" spellCheck={false} rows={18} style={{ width: '100%', marginTop: 6 }} value={text} onChange={(e) => setText(e.target.value)} />
          {check && (
            <div style={{ marginTop: 6 }}>
              {check.errors.map((m) => <div key={m} className="error" style={{ marginBottom: 4 }}>{m}</div>)}
              {check.warnings.map((m) => <div key={m} className="notice" style={{ marginBottom: 4 }}>{m}</div>)}
              {check.ok && !check.errors.length && <div className="notice">Looks good{check.debug?.ran ? ': dbt debug passed.' : '.'}</div>}
              {check.debug && <pre className="mono" style={{ fontSize: 11, maxHeight: 180, overflow: 'auto' }}>{check.debug.output}</pre>}
            </div>
          )}
          <div className="row" style={{ marginTop: 6 }}>
            <select value={debugTarget} onChange={(e) => setDebugTarget(e.target.value)} title="Also try this target with dbt debug">
              <option value="">Check file only</option>
              {data.targets.map((t) => <option key={t} value={t}>Also run dbt debug on {t}</option>)}
            </select>
            <button disabled={busy} onClick={runCheck}>Check</button>
            <button className="primary" disabled={busy} onClick={save}>Check and save</button>
            <button className="ghost" onClick={() => setText(null)}>Close</button>
          </div>
        </div>
      )}
    </div>
  )
}
