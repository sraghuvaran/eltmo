import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Role } from '../api'
import { useSession } from '../components/auth'
import Combobox from '../components/Combobox'
import { Empty, ErrorBox, useApi, Pending } from '../components/common'

interface Data {
  restricted_by_default: boolean
  projects: { id: number; name: string; restricted: boolean; environments: { id: number; name: string }[] }[]
  users: { id: number; username: string; name: string | null; role: Role }[]
  teams: { id: number; name: string; members: number }[]
  grants: { id: number; project_id: number; environment_id: number | null; principal: 'user' | 'team'; principal_id: number; role: Role; source: string | null }[]
}
type Project = Data['projects'][number]
type Pick = Role | ''
const ROLES: Role[] = ['viewer', 'steward', 'developer', 'admin']
const ROLE_HELP: Record<string, string> = {
  viewer: 'Can look at everything in the project.',
  steward: 'Data steward: can also change owners, certification, PII tags, product status and the glossary, with no code access.',
  developer: 'Can also edit code and run their own work.',
  admin: 'Can also manage the project, its access and settings.',
}

export default function Assignments() {
  const { me, can } = useSession()
  const ok = can('admin') && me.auth_enabled
  const { data, error: loadError, reload } = useApi<Data>(ok ? '/api/assignments' : null)
  const [view, setView] = useState<'project' | 'person'>('project')
  const [error, setError] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)

  if (!me.auth_enabled) return <Empty>Sign-in is turned off on this server. Set <code>ELTMO_AUTH=on</code> first.</Empty>
  if (!ok) return <Empty>Only admins can assign projects.</Empty>

  // one place that writes: set (or clear) one person's or team's role in each listed project
  const assign = async (principal: 'user' | 'team', principalId: number, projects: Record<number, Pick>, note: string) => {
    setError(null)
    setMsg(null)
    try {
      await api.put('/api/assignments', { principal, principal_id: principalId, projects: Object.fromEntries(Object.entries(projects).map(([k, v]) => [k, v || null])) })
      setMsg(note)
      reload()
      return true
    } catch (e) {
      setError((e as Error).message)
      return false
    }
  }
  const setDefault = async (v: boolean) => {
    setError(null)
    try {
      await api.put('/api/assignments/defaults', { restricted_by_default: v })
      reload()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Project assignments</h1>
          <div className="sub">Decide who can work in each project, and in what role. Projects marked restricted are hidden from everyone who is not assigned.</div>
        </div>
      </div>
      <ErrorBox error={error} />
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      <div className="tabs">
        <button className={view === 'project' ? 'on' : ''} onClick={() => { setView('project'); setMsg(null) }}>By project</button>
        <button className={view === 'person' ? 'on' : ''} onClick={() => { setView('person'); setMsg(null) }}>By person or team</button>
      </div>
      {!data ? <Pending error={loadError} /> : (view === 'project'
        ? <ByProject data={data} assign={assign} />
        : <ByPerson data={data} assign={assign} />)}
      <div className="panel" style={{ marginTop: 16 }}>
        <label className="row">
          <input type="checkbox" checked={!!data?.restricted_by_default} onChange={(e) => setDefault(e.target.checked)} />
          Hide new projects from everyone until they are assigned
        </label>
        <div className="hint">Global admins always see every project. People are also reached through their teams and through single sign-on group rules, shown as “via sign-in”.</div>
      </div>
    </>
  )
}

type Assign = (principal: 'user' | 'team', id: number, projects: Record<number, Pick>, note: string) => Promise<boolean>

const userLabel = (u: Data['users'][number]) => (u.name && u.name !== u.username ? `${u.name} (${u.username})` : u.username)

/** Project first: pick a project, see exactly who has access, add or change people and teams right there. */
function ByProject({ data, assign }: { data: Data; assign: Assign }) {
  const [pid, setPid] = useState('')
  const [adding, setAdding] = useState<string[]>([])
  const [role, setRole] = useState<Role>('viewer')
  const [filter, setFilter] = useState('')
  useEffect(() => { if (!pid && data.projects.length) setPid(String(data.projects[0].id)) }, [data.projects, pid])
  const project: Project | undefined = data.projects.find((p) => String(p.id) === pid)
  const userById = useMemo(() => new Map(data.users.map((u) => [u.id, u])), [data.users])
  const teamById = useMemo(() => new Map(data.teams.map((t) => [t.id, t])), [data.teams])

  const people = (project ? data.grants.filter((g) => g.project_id === project.id && g.environment_id === null) : [])
    .map((g) => {
      const u = g.principal === 'user' ? userById.get(g.principal_id) : undefined
      const t = g.principal === 'team' ? teamById.get(g.principal_id) : undefined
      const name = u ? userLabel(u) : t ? t.name : `#${g.principal_id}`
      return { g, name, kind: g.principal === 'team' ? `team · ${t?.members ?? 0} members` : 'person' }
    })
    .filter((r) => r.name.toLowerCase().includes(filter.toLowerCase()))
    .sort((a, b) => a.name.localeCompare(b.name))
  const envGrants = project ? data.grants.filter((g) => g.project_id === project.id && g.environment_id !== null) : []
  const assigned = new Set((project ? data.grants.filter((g) => g.project_id === project.id && g.environment_id === null) : []).map((g) => `${g.principal}:${g.principal_id}`))
  const options = [
    ...data.teams.map((t) => ({ value: `team:${t.id}`, label: t.name, hint: `team · ${t.members} members` })),
    ...data.users.map((u) => ({ value: `user:${u.id}`, label: userLabel(u), hint: `person · ${u.role}` })),
  ].filter((o) => !assigned.has(o.value))

  if (!data.projects.length) return <div className="panel hint">No projects yet.</div>
  const add = async () => {
    if (!project || !adding.length) return
    const done = await Promise.all(adding.map((v) => { const [k, id] = v.split(':'); return assign(k as 'user' | 'team', Number(id), { [project.id]: role }, '') }))
    if (done.every(Boolean)) { setAdding([]) }
  }
  return (
    <div className="panel">
      <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
        <div className="field" style={{ flex: 1, minWidth: 220 }}>
          <label>Project</label>
          <Combobox ariaLabel="Project" value={pid} onChange={setPid} placeholder="Choose a project"
            options={data.projects.map((p) => ({ value: String(p.id), label: p.name, hint: p.restricted ? 'restricted' : 'everyone can view' }))} />
        </div>
        {project && (project.restricted
          ? <span className="badge b-warn">restricted: only assigned people see it</span>
          : <span className="badge">everyone can view</span>)}
      </div>

      {project && (
        <>
          <h3 style={{ margin: '18px 0 8px' }}>Add people or teams</h3>
          <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
            <div className="field" style={{ flex: 3, minWidth: 220 }}>
              <label>Who</label>
              <Combobox multiple ariaLabel="Add people or teams" value={adding} onChange={setAdding} options={options} placeholder="Search people and teams" />
            </div>
            <div className="field">
              <label>Role</label>
              <select aria-label="Role for new members" value={role} onChange={(e) => setRole(e.target.value as Role)}>
                {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
              </select>
            </div>
            <button className="primary" disabled={!adding.length} onClick={add}>Add {adding.length > 1 ? `${adding.length} to project` : 'to project'}</button>
          </div>
          <div className="hint">{ROLE_HELP[role]} Adding a team gives every member of the team this role.</div>

          <div className="row" style={{ justifyContent: 'space-between', margin: '18px 0 8px' }}>
            <h3 style={{ margin: 0 }}>Who has access ({people.length})</h3>
            <input placeholder="Filter" aria-label="Filter members" value={filter} onChange={(e) => setFilter(e.target.value)} style={{ maxWidth: 220 }} />
          </div>
          <div className="table-wrap"><div style={{ minWidth: 480 }}>
            <table>
              <thead><tr><th>Name</th><th>Type</th><th>Role</th><th /></tr></thead>
              <tbody>
                {people.map(({ g, name, kind }) => (
                  <tr key={g.id}>
                    <td><b>{name}</b>{g.source === 'sso' && <span className="hint"> via sign-in</span>}</td>
                    <td className="hint">{kind}</td>
                    <td>
                      <select aria-label={`Role of ${name}`} value={g.role} onChange={(e) => assign(g.principal, g.principal_id, { [project.id]: e.target.value as Role }, `Changed ${name} to ${e.target.value}.`)}>
                        {[...new Set<Role>([...ROLES, g.role])].map((r) => <option key={r} value={r}>{r}</option>)}
                      </select>
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button aria-label={`Remove ${name}`} onClick={() => assign(g.principal, g.principal_id, { [project.id]: '' }, `Removed ${name} from ${project.name}.`)}>Remove</button>
                    </td>
                  </tr>
                ))}
                {!people.length && <tr><td colSpan={4} className="hint">{filter ? 'No one matches.' : project.restricted ? 'No one is assigned yet, so only global admins can see this project.' : 'No one is assigned. Everyone can still view it because it is not restricted.'}</td></tr>}
              </tbody>
            </table></div>
          </div>
          {!!envGrants.length && (
            <div className="hint" style={{ marginTop: 8 }}>
              {envGrants.length} environment-specific {envGrants.length === 1 ? 'role' : 'roles'} also exist. <Link to={`/p/${project.id}/access`}>Manage per-environment access</Link>
            </div>
          )}
        </>
      )}
    </div>
  )
}

/** Person first: pick a person or team, set their role in every project at once. */
function ByPerson({ data, assign }: { data: Data; assign: Assign }) {
  const [who, setWho] = useState('')
  const [draft, setDraft] = useState<Record<number, Pick>>({})
  const [filter, setFilter] = useState('')
  const [principal, principalId] = who ? [who.split(':')[0] as 'user' | 'team', Number(who.split(':')[1])] : [null, 0]
  const current = useMemo(() => {
    const out: Record<number, { role: Role; source: string | null }> = {}
    for (const g of data.grants) {
      if (g.principal === principal && g.principal_id === principalId && g.environment_id === null) out[g.project_id] = { role: g.role, source: g.source }
    }
    return out
  }, [data, principal, principalId])
  useEffect(() => setDraft(Object.fromEntries(Object.entries(current).map(([k, v]) => [k, v.role]))), [current])

  const changed = data.projects.filter((p) => (draft[p.id] ?? '') !== (current[p.id]?.role ?? ''))
  const projects = data.projects.filter((p) => p.name.toLowerCase().includes(filter.toLowerCase()))
  const env = (p: Project, id: number | null) => (id === null ? 'whole project' : p.environments.find((e) => e.id === id)?.name ?? `#${id}`)
  const count = (pid: number) => data.grants.filter((x) => x.project_id === pid && x.environment_id === null).length
  const save = async () => {
    if (!principal) return
    await assign(principal, principalId, Object.fromEntries(changed.map((p) => [p.id, draft[p.id] ?? ''])), `Saved ${changed.length} change${changed.length === 1 ? '' : 's'}.`)
  }

  return (
    <div className="panel">
      <div className="row" style={{ gap: 12, alignItems: 'flex-end' }}>
        <div className="field" style={{ flex: 1, minWidth: 220 }}>
          <label>Person or team</label>
          <Combobox ariaLabel="Person or team" value={who} onChange={setWho} placeholder="Search people and teams"
            options={[
              ...data.teams.map((t) => ({ value: `team:${t.id}`, label: t.name, hint: `team · ${t.members} members` })),
              ...data.users.map((u) => ({ value: `user:${u.id}`, label: userLabel(u), hint: `person · ${u.role}` })),
            ]} />
        </div>
        <input placeholder="Filter projects" aria-label="Filter projects" value={filter} onChange={(e) => setFilter(e.target.value)} style={{ maxWidth: 220 }} />
        <button className="primary" disabled={!who || !changed.length} onClick={save}>{changed.length ? `Save ${changed.length} change${changed.length === 1 ? '' : 's'}` : 'Save changes'}</button>
      </div>
      {!who && <div className="hint" style={{ marginTop: 10 }}>Pick a person or team to see and set their projects.</div>}
      {who && (
        <div className="table-wrap" style={{ marginTop: 14 }}><div style={{ minWidth: 560 }}>
          <table>
            <thead><tr><th>Project</th><th>Visibility</th><th>Assigned</th><th>Role for {principal === 'team' ? 'this team' : 'this person'}</th></tr></thead>
            <tbody>
              {projects.map((p) => {
                const cur = current[p.id]
                const envGrants = data.grants.filter((g) => g.project_id === p.id && g.principal === principal && g.principal_id === principalId && g.environment_id !== null)
                return (
                  <tr key={p.id}>
                    <td><b>{p.name}</b></td>
                    <td>{p.restricted ? <span className="badge b-warn">restricted</span> : <span className="badge">everyone can view</span>}</td>
                    <td className="hint">{count(p.id)} {count(p.id) === 1 ? 'person or team' : 'people and teams'}</td>
                    <td>
                      <select aria-label={`Role in ${p.name}`} value={draft[p.id] ?? ''} onChange={(e) => setDraft({ ...draft, [p.id]: e.target.value as Pick })}>
                        <option value="">not assigned</option>
                        {ROLES.map((r) => <option key={r} value={r}>{r}</option>)}
                      </select>
                      {cur?.source === 'sso' && <span className="hint"> via sign-in</span>}
                      {envGrants.map((g) => <div key={g.id} className="hint">{g.role} in {env(p, g.environment_id)}</div>)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table></div>
        </div>
      )}
    </div>
  )
}
