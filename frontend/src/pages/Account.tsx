import { useState } from 'react'
import { api, type ApiToken, type Project, type Role } from '../api'
import { ROLE_HELP, useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi } from '../components/common'

export default function Account() {
  const { me, user, refresh } = useSession()
  const { data: tokens, reload } = useApi<ApiToken[]>(me.auth_enabled ? '/api/me/tokens' : null)
  const [name, setName] = useState('')
  const [days, setDays] = useState(90)
  const [cap, setCap] = useState<'' | Role>('')
  const [scope, setScope] = useState<number[]>([])
  const { data: projects } = useApi<Project[]>(me.auth_enabled ? '/api/projects' : null)
  const [created, setCreated] = useState<ApiToken | null>(null)
  const [pw, setPw] = useState({ current: '', new: '' })
  const [msg, setMsg] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const connected = new URLSearchParams(window.location.search).get('github') === 'connected'
  const hasGithubLogin = me.providers.some((p) => p.id === 'github')

  const run = async (fn: () => Promise<unknown>, ok?: string) => {
    setError(null)
    setMsg(null)
    try {
      await fn()
      if (ok) setMsg(ok)
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (!me.auth_enabled) {
    return <Empty>Sign-in is turned off on this server, so there are no personal accounts. See the README to turn it on for your team.</Empty>
  }

  return (
    <>
      <div className="page-head"><div><h1>Your account</h1><div className="sub">{user.name} · {user.email ?? user.username}</div></div></div>
      <ErrorBox error={error} />
      {(msg || connected) && <div className="notice" style={{ marginBottom: 12 }}>{msg ?? 'GitHub is connected. Your commits, pushes and pull requests now use your own GitHub account.'}</div>}
      <div className="grid g2">
        <div className="panel">
          <h2>Role</h2>
          <p><span className="badge b-accent">{user.role}</span> {ROLE_HELP[user.role]}.</p>
          <p className="hint">An admin can change your role on the Users page.</p>

          <h2 style={{ marginTop: 20 }}>GitHub</h2>
          {user.has_github_token ? (
            <p>Connected as <b>{user.github_login}</b>. Commits, pushes and pull requests you make in Eltmo use this account.</p>
          ) : (
            <p className="hint">Connect GitHub so your pushes and pull requests come from you. Until then they use the shared service token, if an admin set one.</p>
          )}
          <div className="row">
            {hasGithubLogin && <a className="button" href="/api/auth/oauth/github/start?link=true">{user.has_github_token ? 'Reconnect GitHub' : 'Connect GitHub'}</a>}
            {user.has_github_token && <button className="ghost danger" onClick={() => window.confirm('Disconnect your GitHub account?') && run(async () => { await api.del('/api/me/github'); refresh() }, 'GitHub disconnected.')}>Disconnect</button>}
            {!hasGithubLogin && <span className="hint">An admin needs to set up the GitHub app first (see the deploy guide).</span>}
          </div>

          {user.provider === 'local' && (
            <>
              <h2 style={{ marginTop: 20 }}>Password</h2>
              <div className="field"><label>Current password</label><input type="password" value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} /></div>
              <div className="field"><label>New password</label><input type="password" minLength={10} value={pw.new} onChange={(e) => setPw({ ...pw, new: e.target.value })} /><div className="hint">At least 10 characters.</div></div>
              <button disabled={!pw.new} onClick={() => run(async () => { await api.put('/api/me/password', pw); setPw({ current: '', new: '' }) }, 'Password changed.')}>Change password</button>
            </>
          )}
        </div>

        <div className="panel">
          <h2>API tokens</h2>
          <p className="hint">
            For Airflow, CI and scripts: send <code>Authorization: Bearer &lt;token&gt;</code>. A token can do what
            your role allows, so make one per tool, give it the least access it needs, and delete it when you no longer need it.
            For a tool that is not a person, ask an admin for a service account.
          </p>
          <div className="row" style={{ flexWrap: 'nowrap', marginBottom: 8 }}>
            <input placeholder="What will use it, e.g. Airflow prod" style={{ flex: 1 }} value={name} onChange={(e) => setName(e.target.value)} />
            <select value={days} onChange={(e) => setDays(Number(e.target.value))} aria-label="Expires">
              <option value={30}>30 days</option><option value={90}>90 days</option><option value={365}>1 year</option><option value={0}>No expiry</option>
            </select>
            <button className="primary" disabled={!name.trim()} onClick={() => run(async () => {
              setCreated(await api.post<ApiToken>('/api/me/tokens', { name, days, role: cap || null, project_ids: scope.length ? scope : null }))
              setName('')
              reload()
            })}>Create</button>
          </div>
          <div className="row" style={{ marginBottom: 8 }}>
            <label className="hint">Access</label>
            <select value={cap} onChange={(e) => setCap(e.target.value as '' | Role)} aria-label="Role of the token">
              <option value="">Same as mine ({user.role})</option>
              {(['viewer', 'developer'] as Role[]).filter((r) => r !== user.role && !(user.role === 'viewer')).map((r) => <option key={r} value={r}>Only {r}</option>)}
            </select>
            <select value="" onChange={(e) => e.target.value && setScope([...scope, Number(e.target.value)])} aria-label="Limit to projects">
              <option value="">{scope.length ? 'Add another project…' : 'All my projects'}</option>
              {projects?.filter((p) => !scope.includes(p.id)).map((p) => <option key={p.id} value={p.id}>Only {p.name}</option>)}
            </select>
            {scope.map((id) => <span key={id} className="badge">{projects?.find((p) => p.id === id)?.name ?? id} <a onClick={() => setScope(scope.filter((x) => x !== id))}>×</a></span>)}
          </div>
          {created && (
            <div className="token-once">
              <b>Copy this token now.</b> It won't be shown again.
              <div className="mono" style={{ marginTop: 6 }}>{created.token}</div>
            </div>
          )}
          {tokens?.length ? (
            <div className="table-wrap">
              <table>
                <thead><tr><th>Name</th><th>Starts with</th><th>Access</th><th>Last used</th><th>Expires</th><th /></tr></thead>
                <tbody>
                  {tokens.map((t) => (
                    <tr key={t.id}>
                      <td>{t.name}</td><td className="mono">{t.prefix}…</td>
                      <td>{t.role_cap ?? 'full'}{t.project_ids ? ` · ${t.project_ids.length} project${t.project_ids.length === 1 ? '' : 's'}` : ''}</td>
                      <td>{fmtTime(t.last_used_at)}</td>
                      <td>{t.expires_at ? fmtTime(t.expires_at) : 'never'}</td>
                      <td style={{ whiteSpace: 'nowrap' }}>
                        <button className="ghost" title="New secret, same settings; the old one stops working now" onClick={() => run(async () => { setCreated(await api.post<ApiToken>(`/api/me/tokens/${t.id}/rotate`, {})); reload() })}>Rotate</button>
                        <button className="ghost danger" onClick={() => window.confirm(`Delete the token ${t.name}? Anything using it stops working.`) && run(async () => { await api.del(`/api/me/tokens/${t.id}`); reload() })}>Delete</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <p className="hint">No tokens yet.</p>}
        </div>
      </div>
    </>
  )
}
