import { useState } from 'react'
import { api, type Role, type Team, type User } from '../api'
import { ROLE_HELP, useSession } from '../components/auth'
import { Empty, ErrorBox, fmtTime, useApi, Pending } from '../components/common'

const ROLES: Role[] = ['consumer', 'viewer', 'steward', 'developer', 'admin']

export default function Users() {
  const { me, user: self, can } = useSession()
  const { data: users, error: loadError, reload } = useApi<User[]>(can('admin') && me.auth_enabled ? '/api/users' : null)
  const [form, setForm] = useState({ username: '', name: '', email: '', role: 'developer' as Role, password: '' })
  const [error, setError] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)

  if (!me.auth_enabled) return <Empty>Sign-in is turned off on this server. Set <code>ELTMO_AUTH=on</code> to manage users.</Empty>
  if (!can('admin')) return <Empty>Only admins can manage users.</Empty>

  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    setError(null)
    setMsg(null)
    try {
      await fn()
      reload()
      if (ok) setMsg(ok)
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const [editing, setEditing] = useState<{ id: number; name: string; email: string } | null>(null)
  const resetPassword = (u: User) => {
    const pw = window.prompt(`New password for ${u.username} (at least 10 characters). Their sessions will end.`)
    if (pw) act(() => api.patch(`/api/users/${u.id}`, { password: pw }), `Password for ${u.username} changed.`)
  }

  if (!users) return <Pending error={loadError} />
  return (
    <>
      <div className="page-head">
        <div><h1>Users</h1><div className="sub">Who can sign in, and what they can do.</div></div>
      </div>
      <ErrorBox error={error} />
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      <div className="grid" style={{ gridTemplateColumns: 'minmax(0, 3fr) minmax(280px, 1fr)' }}>
        <div className="panel">
          <div className="table-wrap">
            <table>
              <thead><tr><th>User</th><th>Role</th><th>GitHub</th><th>Last sign-in</th><th /></tr></thead>
              <tbody>
                {users?.map((u) => (
                  <tr key={u.id} style={{ opacity: u.disabled ? 0.5 : 1 }}>
                    <td>
                      {editing?.id === u.id ? (
                        <form className="row" style={{ flexWrap: 'wrap', marginBottom: 4 }} onSubmit={(e) => { e.preventDefault(); act(async () => { await api.patch(`/api/users/${u.id}`, { name: editing.name, email: editing.email }); setEditing(null) }, `${u.username} saved.`) }}>
                          <input aria-label="Full name" placeholder="Full name" value={editing.name} onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
                          <input aria-label="Email" type="email" placeholder="Email" value={editing.email} onChange={(e) => setEditing({ ...editing, email: e.target.value })} />
                          <button className="primary">Save</button><button type="button" className="ghost" onClick={() => setEditing(null)}>Cancel</button>
                        </form>
                      ) : <b>{u.name || u.username}</b>} {u.disabled && <span className="badge b-warn">disabled</span>}
                      <div className="hint">{u.username}{u.email ? ` · ${u.email}` : ''} · {u.provider === 'oidc' ? 'SSO' : u.provider === 'local' ? 'password' : u.provider === 'service' ? 'service account' : u.provider}</div>
                      {!!u.sso_groups?.length && <div className="hint">groups: {u.sso_groups.join(', ')}</div>}
                    </td>
                    <td>
                      <select value={u.role} disabled={u.id === self.id} onChange={(e) => act(() => api.patch(`/api/users/${u.id}`, { role: e.target.value }))}>
                        {ROLES.map((r) => <option key={r}>{r}</option>)}
                      </select>
                      {u.role_source === 'sso' && <div className="hint">set by sign-in groups</div>}
                      {u.role_source === 'manual' && u.provider !== 'local' && u.provider !== 'service' && (
                        <div className="hint">pinned · <a onClick={() => act(() => api.patch(`/api/users/${u.id}`, { role_source: 'sso' }), `${u.username}'s role now follows their groups at next sign-in.`)}>let groups manage</a></div>
                      )}
                    </td>
                    <td>{u.github_login ?? '–'}</td>
                    <td style={{ whiteSpace: 'nowrap' }}>{fmtTime(u.last_login_at)}</td>
                    <td className="actions-cell" style={{ textAlign: 'right', whiteSpace: 'normal' }}>
                      <button className="ghost" onClick={() => setEditing({ id: u.id!, name: u.name ?? '', email: u.email ?? '' })}>Edit</button>
                      {u.id !== self.id && (
                        <>
                          {u.provider === 'local' && <button className="ghost" onClick={() => resetPassword(u)}>Reset password</button>}
                          <button className="ghost" onClick={() => act(() => api.patch(`/api/users/${u.id}`, { disabled: !u.disabled }))}>{u.disabled ? 'Enable' : 'Disable'}</button>
                          <button className="ghost danger" onClick={() => window.confirm(`Delete ${u.username}? Their run history is kept.`) && act(() => api.del(`/api/users/${u.id}`))}>Delete</button>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div className="panel">
          <h2>Add a user</h2>
          <p className="hint">People who sign in with GitHub or SSO get an account automatically. Add someone here to give them a password, or a role before their first sign-in.</p>
          <div className="field"><label>Username</label><input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></div>
          <div className="field"><label>Full name</label><input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></div>
          <div className="field"><label>Email</label><input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /><div className="hint">Matched when they sign in with GitHub or SSO.</div></div>
          <div className="field">
            <label>Role</label>
            <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select>
            <div className="hint">{ROLE_HELP[form.role]}.</div>
          </div>
          <div className="field"><label>Password (optional)</label><input type="password" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /><div className="hint">Leave empty for GitHub or SSO users.</div></div>
          <button className="primary" disabled={!form.username.trim()} onClick={() => act(async () => {
            await api.post('/api/users', { ...form, password: form.password || null })
            setForm({ username: '', name: '', email: '', role: 'developer', password: '' })
          }, 'User added.')}>Add user</button>
        </div>
      </div>
      <Teams users={users ?? []} />
    </>
  )
}

function Teams({ users }: { users: User[] }) {
  const { data: teams, reload } = useApi<Team[]>('/api/teams')
  const [name, setName] = useState('')
  const [error, setError] = useState<string | null>(null)
  const act = async (fn: () => Promise<unknown>) => {
    setError(null)
    try {
      await fn()
      reload()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const [renaming, setRenaming] = useState<{ id: number; name: string; description: string } | null>(null)
  const save = (t: Team, members: number[]) =>
    act(() => api.put(`/api/teams/${t.id}`, { name: t.name, description: t.description, member_ids: members }))
  return (
    <div className="panel" style={{ marginTop: 16 }}>
      <div className="spread">
        <div><h2>Teams</h2><div className="hint">Give a team a role in a project or environment on that project's Access page.</div></div>
        <form className="row" onSubmit={(e) => { e.preventDefault(); act(async () => { await api.post('/api/teams', { name }); setName('') }) }}>
          <input placeholder="New team name" value={name} onChange={(e) => setName(e.target.value)} />
          <button className="primary" disabled={!name.trim()}>Add team</button>
        </form>
      </div>
      <ErrorBox error={error} />
      {teams && !teams.length && <div className="hint" style={{ marginTop: 8 }}>No teams yet.</div>}
      {!!teams?.length && (
        <table>
          <thead><tr><th>Team</th><th>Members</th><th /></tr></thead>
          <tbody>
            {teams.map((t) => (
              <tr key={t.id}>
                <td>
                  {renaming?.id === t.id ? (
                    <form className="row" style={{ flexWrap: 'wrap' }} onSubmit={(e) => { e.preventDefault(); act(async () => { await api.put(`/api/teams/${t.id}`, { name: renaming.name, description: renaming.description, member_ids: t.members.map((m) => m.id) }); setRenaming(null) }) }}>
                      <input aria-label="Team name" value={renaming.name} onChange={(e) => setRenaming({ ...renaming, name: e.target.value })} />
                      <input aria-label="Team description" placeholder="Description" value={renaming.description} onChange={(e) => setRenaming({ ...renaming, description: e.target.value })} />
                      <button className="primary" disabled={!renaming.name.trim()}>Save</button><button type="button" className="ghost" onClick={() => setRenaming(null)}>Cancel</button>
                    </form>
                  ) : <><b>{t.name}</b>{t.description && <div className="hint">{t.description}</div>}</>}
                </td>
                <td>
                  <div className="chip-row" style={{ alignItems: 'center' }}>
                    {t.members.map((m) => (
                      <span key={m.id} className="chip">{m.username} <button className="link" title="Remove" onClick={() => save(t, t.members.filter((x) => x.id !== m.id).map((x) => x.id))}>✕</button></span>
                    ))}
                    <select value="" aria-label={`Add someone to ${t.name}`} onChange={(e) => e.target.value && save(t, [...t.members.map((x) => x.id), Number(e.target.value)])}>
                      <option value="">+ Add member</option>
                      {users.filter((u) => u.id && !t.members.some((m) => m.id === u.id)).map((u) => <option key={u.id} value={u.id!}>{u.username}</option>)}
                    </select>
                  </div>
                </td>
                <td style={{ textAlign: 'right' }}>
                  <button className="ghost" onClick={() => setRenaming({ id: t.id, name: t.name, description: t.description ?? '' })}>Edit</button>
                  <button className="ghost danger" onClick={() => window.confirm(`Delete the team ${t.name}? Its access grants are removed.`) && act(() => api.del(`/api/teams/${t.id}`))}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  )
}
