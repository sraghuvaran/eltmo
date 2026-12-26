import { useState } from 'react'
import { api, type ApiToken, type Project, type Role, type User } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Pending } from '../components/common'

export default function Tokens() {
  const { me, can } = useSession()
  const ok = can('admin') && me.auth_enabled
  const { data: tokens, error: loadError, reload } = useApi<ApiToken[]>(ok ? '/api/tokens' : null)
  const { data: users, reload: reloadUsers } = useApi<User[]>(ok ? '/api/users' : null)
  const { data: projects } = useApi<Project[]>(ok ? '/api/projects' : null)
  const [svc, setSvc] = useState({ name: '', role: 'developer' as Role, description: '' })
  const [error, setError] = useState<string | null>(null)
  const [created, setCreated] = useState<ApiToken | null>(null)
  const [form, setForm] = useState<{ user: number | null; name: string; days: number; role: '' | Role; project: number | '' }>({ user: null, name: '', days: 90, role: '', project: '' })
  if (!me.auth_enabled) return <Empty>Sign-in is turned off on this server.</Empty>
  if (!ok) return <Empty>Only admins can manage API tokens.</Empty>
  const accounts = users?.filter((u) => u.service) ?? []
  const act = async (fn: () => Promise<unknown>) => {
    setError(null)
    try {
      await fn()
      reload()
      reloadUsers()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const name = (id: number) => projects?.find((p) => p.id === id)?.name ?? `#${id}`
  if (!tokens) return <Pending error={loadError} />
  return (
    <>
      <div className="page-head"><div><h1>API tokens and service accounts</h1><div className="sub">Every token on this server, and the accounts that tools use instead of a person.</div></div></div>
      <ErrorBox error={error} />
      {created && (
        <div className="token-once" style={{ marginBottom: 12 }}>
          <b>Copy this token now.</b> It won't be shown again.
          <div className="mono" style={{ marginTop: 6 }}>{created.token}</div>
        </div>
      )}
      <div className="grid" style={{ gridTemplateColumns: 'minmax(0, 3fr) minmax(280px, 1fr)' }}>
        <div className="panel">
          <div className="table-wrap">
            <table>
              <thead><tr><th>Token</th><th>Owner</th><th>Access</th><th>Last used</th><th>Expires</th><th /></tr></thead>
              <tbody>
                {tokens?.map((t) => (
                  <tr key={t.id}>
                    <td><b>{t.name}</b><div className="hint mono">{t.prefix}…</div></td>
                    <td>{t.owner}{t.owner_provider === 'service' && <span className="badge" style={{ marginLeft: 4 }}>service</span>}</td>
                    <td>{t.role_cap ?? 'owner’s role'}{t.project_ids ? ` · ${t.project_ids.map(name).join(', ')}` : ' · all projects'}</td>
                    <td>{fmtTime(t.last_used_at)}</td>
                    <td>{t.expires_at ? fmtTime(t.expires_at) : <span className="badge b-warn">never</span>}</td>
                    <td style={{ whiteSpace: 'nowrap', textAlign: 'right' }}>
                      <button className="ghost" onClick={() => act(async () => setCreated(await api.post<ApiToken>(`/api/tokens/${t.id}/rotate`, { grace_hours: 24 })))} title="New secret now; the old one works for 24 more hours">Rotate</button>
                      <button className="ghost danger" onClick={() => window.confirm(`Revoke ${t.name}? Anything using it stops working.`) && act(() => api.del(`/api/tokens/${t.id}`))}>Revoke</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {tokens && !tokens.length && <p className="hint">No tokens yet.</p>}
        </div>
        <div>
          <div className="panel" style={{ marginBottom: 16 }}>
            <h2>New service account</h2>
            <p className="hint">For Airflow, CI or a script. It cannot sign in; it only uses tokens, with the role you give it here.</p>
            <div className="field"><label>Name</label><input placeholder="airflow" value={svc.name} onChange={(e) => setSvc({ ...svc, name: e.target.value })} /></div>
            <div className="field"><label>Role</label>
              <select value={svc.role} onChange={(e) => setSvc({ ...svc, role: e.target.value as Role })}>
                <option>viewer</option><option>developer</option><option>admin</option>
              </select>
            </div>
            <button className="primary" disabled={!svc.name.trim()} onClick={() => act(async () => { await api.post('/api/service-accounts', svc); setSvc({ ...svc, name: '' }) })}>Create account</button>
          </div>
          <div className="panel">
            <h2>New token for an account</h2>
            <div className="field"><label>Account</label>
              <select value={form.user ?? ''} onChange={(e) => setForm({ ...form, user: Number(e.target.value) || null })}>
                <option value="">Choose…</option>{accounts.map((u) => <option key={u.id!} value={u.id!}>{u.username} ({u.role})</option>)}
              </select>
            </div>
            <div className="field"><label>Name</label><input placeholder="prod scheduler" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
            <div className="row">
              <select value={form.days} onChange={(e) => setForm({ ...form, days: Number(e.target.value) })}>
                <option value={30}>30 days</option><option value={90}>90 days</option><option value={365}>1 year</option>
              </select>
              <select value={form.project} onChange={(e) => setForm({ ...form, project: Number(e.target.value) || '' })}>
                <option value="">All projects</option>{projects?.map((p) => <option key={p.id} value={p.id}>Only {p.name}</option>)}
              </select>
            </div>
            <button className="primary" style={{ marginTop: 8 }} disabled={!form.user || !form.name.trim()} onClick={() => act(async () => {
              setCreated(await api.post<ApiToken>(`/api/service-accounts/${form.user}/tokens`, { name: form.name, days: form.days, role: form.role || null, project_ids: form.project ? [form.project] : null }))
              setForm({ ...form, name: '' })
            })}>Create token</button>
          </div>
        </div>
      </div>
    </>
  )
}
