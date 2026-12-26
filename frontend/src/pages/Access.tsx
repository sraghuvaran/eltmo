import { useState } from 'react'
import { useParams } from 'react-router-dom'
import { api, type ProjectAccess, type Role } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, useApi, Pending } from '../components/common'
import { ResizableGrid } from '../components/panes'

const ROLES: Role[] = ['consumer', 'viewer', 'steward', 'developer', 'admin']
const CELL: Record<string, string> = { admin: 'b-accent', developer: 'b-ok', viewer: '', none: 'b-warn' }

const CONSUMER_PAGES = ['catalog', 'lineage', 'sql', 'metrics', 'reports', 'dashboards', 'glossary', 'monitor', 'data-quality', 'observability', 'health', 'alerts', 'governance', 'contracts']
interface PageAccess {
  pages: { id: string; label: string; section: string }[]
  environments: { id: string; name: string; kind: string }[]
  roles: Role[]
  own_work?: string[]
  hidden: Record<string, Record<string, string[]>>
  defaults: Record<string, Record<string, string[]>>
  customized: boolean
}

// Which pages each role sees in each environment. This only shows or hides links:
// what someone can do still follows their role and whether the environment is read-only.
function MenuPages({ base }: { base: string }) {
  const { data, error, reload } = useApi<PageAccess>(`${base}/page-access`)
  const [picked, setEnv] = useState('')
  const [draft, setDraft] = useState<Record<string, Record<string, string[]>> | null>(null)
  const [err, setErr] = useState<string | null>(null)
  if (error) return <ErrorBox error={error} />
  if (!data) return <div className="panel"><h2>Pages in the menu</h2><p className="hint">Loading…</p></div>
  const hidden = draft ?? data.hidden
  const env = picked || (data.environments.find((e) => e.kind === 'production') ?? data.environments[0])?.id || ''
  const shown = (role: string, page: string) => !(hidden[env]?.[role] ?? []).includes(page)
  const toggle = (role: string, page: string) => {
    const cur = new Set(hidden[env]?.[role] ?? [])
    if (cur.has(page)) cur.delete(page); else cur.add(page)
    setDraft({ ...hidden, [env]: { ...hidden[env], [role]: [...cur] } })
  }
  const save = async (body: object) => {
    setErr(null)
    try { await api.put(`${base}/page-access`, body); setDraft(null); reload() } catch (e) { setErr((e as Error).message) }
  }
  const locked = (role: string, page: string) => (role === 'admin' && (page === 'access' || page === 'settings')) || (role === 'consumer' && !CONSUMER_PAGES.includes(page))
  const roles = data.roles
  const ownWork = data.own_work ?? []
  const isDev = data.environments.find((e) => e.id === env)?.kind === 'development'
  return (
    <div className="panel" style={{ marginTop: 16 }}>
      <h2>Pages in the menu</h2>
      <div className="hint" style={{ marginBottom: 8 }}>
        Choose which pages each role sees in each environment. Develop, Code quality, Git and Deploy do not follow the environment picker, so they are set once, under Development.
        This only shows or hides links; what someone can change still follows their role, and every environment except Development stays read-only for code.
      </div>
      <div style={{ display: 'flex', gap: 6, marginBottom: 8 }}>
        {data.environments.map((e) => <button key={e.id} className={e.id === env ? 'primary' : 'ghost'} onClick={() => setEnv(e.id)}>{e.name}</button>)}
      </div>
      <div className="table-wrap">
        <table>
          <thead><tr><th>Page</th>{roles.map((r) => <th key={r}>{r}</th>)}</tr></thead>
          <tbody>
            {data.pages.map((p, i) => (
              <tr key={p.id}>
                <td>{(i === 0 || data.pages[i - 1].section !== p.section) && p.section ? <div className="hint">{p.section}</div> : null}{p.label}</td>
                {roles.map((r) => locked(r, p.id) || (ownWork.includes(p.id) && !isDev)
                  ? <td key={r} className="hint">{r === 'consumer' && !CONSUMER_PAGES.includes(p.id) ? '–' : locked(r, p.id) ? 'always' : 'as Development'}</td>
                  : <td key={r}><input type="checkbox" aria-label={`${p.label} for ${r} in ${env}`} checked={shown(r, p.id)} onChange={() => toggle(r, p.id)} /></td>)}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {err && <div className="error" style={{ marginTop: 8 }}>{err}</div>}
      <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
        <button className="primary" disabled={!draft} onClick={() => save({ hidden: draft })}>Save</button>
        <button className="ghost" disabled={!draft} onClick={() => setDraft(null)}>Discard changes</button>
        <button className="ghost" disabled={!data.customized && !draft} onClick={() => window.confirm('Go back to the default pages for every role and environment?') && save({ reset: true })}>Reset to defaults</button>
      </div>
    </div>
  )
}

export default function Access() {
  const { projectId } = useParams()
  const base = `/api/projects/${projectId}`
  const { me, can } = useSession()
  const { data, error, reload } = useApi<ProjectAccess>(can('admin') && me.auth_enabled ? `${base}/access` : null)
  const [form, setForm] = useState({ who: '', role: 'developer' as Role, env: '' })
  const [err, setErr] = useState<string | null>(null)

  if (!me.auth_enabled) return <Empty>Sign-in is turned off on this server, so everyone is an admin. Set <code>ELTMO_AUTH=on</code> to manage access.</Empty>
  if (!can('admin')) return <Empty>Only admins of this project can manage its access.</Empty>
  if (!data) return <Pending error={error} />

  const act = async (fn: () => Promise<unknown>) => {
    setErr(null)
    try {
      await fn()
      reload()
    } catch (e) {
      setErr((e as Error).message)
    }
  }
  const grant = () => {
    const [principal, id] = form.who.split(':')
    act(async () => {
      await api.post(`${base}/grants`, { principal, principal_id: Number(id), role: form.role, environment_id: form.env ? Number(form.env) : null })
      setForm({ ...form, who: '' })
    })
  }
  const envName = (id: number | null) => (id === null ? 'Whole project' : data.environments.find((e) => e.id === id)?.name ?? `#${id}`)

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Access</h1>
          <div className="sub">Who can do what in this project. Everyone starts with their global role; a grant here changes it for the whole project or for one environment.</div>
        </div>
      </div>
      <ErrorBox error={err} />

      <ResizableGrid id="access-side" side="right" def={340} min={240} max={640} align="start">
        <div>
          <div className="panel" style={{ marginBottom: 16 }}>
            <h2>Grants</h2>
            {!data.grants.length ? <div className="hint">No grants yet, so everyone has their global role here.</div> : (
              <table>
                <thead><tr><th>Who</th><th>Where</th><th>Role</th><th>Added by</th><th /></tr></thead>
                <tbody>
                  {data.grants.map((g) => (
                    <tr key={g.id}>
                      <td>{g.principal === 'team' ? <span className="badge">team</span> : null} <b>{g.principal_name}</b></td>
                      <td>{envName(g.environment_id)}</td>
                      <td><span className={'badge ' + CELL[g.role]}>{g.role}</span></td>
                      <td className="hint">{g.created_by ?? '–'}</td>
                      <td style={{ textAlign: 'right' }}><button className="ghost" onClick={() => window.confirm('Remove this access grant? They lose that role immediately.') && act(() => api.del(`/api/grants/${g.id}`))}>Remove</button></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>

          <div className="panel">
            <h2>Effective roles</h2>
            <div className="hint" style={{ marginBottom: 8 }}>What each person can do here, after their global role, their own grants and their teams' grants.</div>
            <div className="table-wrap">
              <table>
                <thead><tr><th>Person</th><th>Global role</th><th>Project</th>{data.environments.map((e) => <th key={e.id}>{e.name}</th>)}</tr></thead>
                <tbody>
                  {data.users.map((u) => (
                    <tr key={u.id}>
                      <td><b>{u.username}</b>{u.name && u.name !== u.username && <div className="hint">{u.name}</div>}</td>
                      <td className="hint">{u.role}</td>
                      <td><span className={'badge ' + CELL[u.project_role]}>{u.project_role === 'none' ? 'no access' : u.project_role}</span></td>
                      {data.environments.map((e) => {
                        const r = u.environment_roles[String(e.id)]
                        return <td key={e.id}><span className={'badge ' + CELL[r]}>{r === 'none' ? 'no access' : r}</span></td>
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <MenuPages base={base} />
        </div>

        <div>
          <div className="panel" style={{ marginBottom: 16 }}>
            <h2>Give access</h2>
            <div className="field">
              <label>Person or team</label>
              <select value={form.who} onChange={(e) => setForm({ ...form, who: e.target.value })}>
                <option value="">Choose…</option>
                {data.teams.length > 0 && <optgroup label="Teams">{data.teams.map((t) => <option key={t.id} value={`team:${t.id}`}>{t.name} ({t.members.length})</option>)}</optgroup>}
                <optgroup label="People">{data.users.map((u) => <option key={u.id} value={`user:${u.id}`}>{u.username}</option>)}</optgroup>
              </select>
            </div>
            <div className="field">
              <label>Where</label>
              <select value={form.env} onChange={(e) => setForm({ ...form, env: e.target.value })}>
                <option value="">Whole project</option>
                {data.environments.map((e) => <option key={e.id} value={e.id}>{e.name} only</option>)}
              </select>
              <div className="hint">An environment grant wins over the project grant, so someone can develop in Development but only view Production.</div>
            </div>
            <div className="field">
              <label>Role</label>
              <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>{ROLES.map((r) => <option key={r}>{r}</option>)}</select>
              <div className="hint">
                {form.role === 'consumer' ? 'Business user: catalog, lineage, dashboards, metrics and read-only SQL on Production only.'
                  : form.role === 'viewer' ? 'Browse code, catalog, lineage, runs and metrics, and run read-only SQL.'
                  : form.role === 'steward' ? 'Data steward: change owners, certification, PII tags, product status and the glossary in any environment, with no code access.'
                  : form.role === 'developer' ? 'Also edit, run dbt and use Git (Development), or run jobs (Staging and Production).'
                  : "Also manage this project's jobs, environments, connections and access."}
              </div>
            </div>
            <button className="primary" disabled={!form.who} onClick={grant}>Give access</button>
          </div>

          <div className="panel">
            <h2>Visibility</h2>
            <label style={{ display: 'flex', gap: 8, alignItems: 'flex-start', cursor: 'pointer' }}>
              <input type="checkbox" style={{ marginTop: 3 }} checked={data.restricted} onChange={(e) => act(() => api.put(`${base}/access`, { restricted: e.target.checked }))} />
              Only people with a grant can see this project
            </label>
            <div className="hint" style={{ marginTop: 6 }}>Global admins always can. Teams and grants are the way in once this is on.</div>
          </div>
        </div>
      </ResizableGrid>
    </>
  )
}
