import { useEffect, useState } from 'react'
import { api, type Role } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, useApi, Pending } from '../components/common'
import { ActionBar } from '../components/ui'
import { SignInSettings } from '../components/ServerSettings'

interface SsoConfig {
  groups_claim: string
  role_groups: Record<Role, string[]>
  team_groups: Record<string, string[]>
  project_groups: { group: string; project_id: number; role: Role }[]
  projects: { id: number; name: string }[]
  deny_unmapped: boolean
  unmapped_role: Role | null
  source: 'app' | 'environment'
  providers: { id: string; label: string }[]
  teams: string[]
  groups_seen: string[]
  managed_users: number
  pinned_users: number
}
interface Preview { role: Role | null; teams: string[]; projects?: Record<string, Role>; matched: boolean; denied: boolean }

const ROLES: Role[] = ['admin', 'developer', 'steward', 'viewer', 'consumer']
const WHO: Record<string, string> = { admin: 'Admins', developer: 'Developers', steward: 'Data stewards', viewer: 'Viewers', consumer: 'Consumers' }
const EXAMPLE: Record<string, string> = { admin: 'data-platform-admins', developer: 'analytics-engineers', steward: 'data-stewards', viewer: 'analysts', consumer: 'everyone' }
const list = (s: string) => s.split(',').map((x) => x.trim()).filter(Boolean)

export default function Sso() {
  const { me, can } = useSession()
  const { data, error: loadError, reload } = useApi<SsoConfig>(can('admin') && me.auth_enabled ? '/api/sso' : null)
  const [claim, setClaim] = useState('groups')
  const [roles, setRoles] = useState<Record<string, string>>({})
  const [teams, setTeams] = useState<Record<string, string>>({})
  const [rules, setRules] = useState<{ group: string; project_id: number | ''; role: Role }[]>([])
  const [deny, setDeny] = useState(false)
  const [fallback, setFallback] = useState<'' | Role>('')
  const [error, setError] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [try_, setTry] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)

  useEffect(() => {
    if (!data) return
    setClaim(data.groups_claim)
    setRoles(Object.fromEntries(ROLES.map((r) => [r, (data.role_groups[r] ?? []).join(', ')])))
    setTeams(Object.fromEntries(data.teams.map((t) => [t, (data.team_groups[t] ?? []).join(', ')])))
    setDeny(data.deny_unmapped)
    setRules(data.project_groups ?? [])
    setFallback(data.unmapped_role ?? '')
    // only when the saved mapping changed: saving the sign-in settings above must not undo edits made here
  }, [data && JSON.stringify([data.groups_claim, data.role_groups, data.team_groups, data.teams, data.project_groups, data.deny_unmapped, data.unmapped_role])])  // eslint-disable-line react-hooks/exhaustive-deps

  if (!me.auth_enabled) return <Empty>Sign-in is off on this server. Turn it on under <a href="/settings">Settings</a> first.</Empty>
  if (!can('admin')) return <Empty>Only admins can set up sign-in.</Empty>

  const body = () => ({
    groups_claim: claim,
    role_groups: Object.fromEntries(ROLES.map((r) => [r, list(roles[r] ?? '')])),
    team_groups: Object.fromEntries(Object.entries(teams).map(([t, g]) => [t, list(g)]).filter(([, g]) => (g as string[]).length)),
    project_groups: rules.filter((r) => r.group.trim() && r.project_id !== ''),
    deny_unmapped: deny,
    unmapped_role: fallback || null,
  })
  const save = async () => {
    setError(null)
    setMsg(null)
    try {
      await api.put('/api/sso', body())
      setMsg('Saved. The mapping applies the next time each person signs in.')
      reload()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const check = async () => {
    setError(null)
    try {
      setPreview(await api.post<Preview>('/api/sso/preview', { groups: list(try_), config: body() }))
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const oidc = data?.providers.some((p) => p.id === 'oidc')
  const github = data?.providers.some((p) => p.id === 'github')

  if (!data) return <Pending error={loadError} />
  return (
    <>
      <div className="page-head">
        <div><h1>Sign-in</h1><div className="sub">How people sign in to Eltmo, who gets in, and what their groups let them do.</div></div>
      </div>
      <SignInSettings onSaved={reload} />
      <div className="page-head" style={{ marginTop: 28 }}>
        <div><h2>Groups</h2><div className="sub">Let your identity provider decide who is an admin, developer or viewer, and who is in which team.</div></div>
        <ActionBar><button className="primary" onClick={save}>Save mapping</button></ActionBar>
      </div>
      <ErrorBox error={error} />
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      {data && !oidc && !github && <div className="notice" style={{ marginBottom: 12 }}>Set up single sign-on or GitHub sign-in above first. Until then there are no groups to read.</div>}
      {data.source === 'environment' && Object.values(data.role_groups).some((g) => g.length > 0) && <div className="hint" style={{ marginBottom: 8 }}>Showing the mapping from environment variables. Saving here replaces it.</div>}
      <div className="grid g2">
        <div className="panel">
          <h2>Roles</h2>
          <p className="hint">Comma-separated group names. Someone in groups for more than one role gets the highest. Names are not case sensitive.
            With GitHub sign-in, groups are organization teams written as <span className="mono">org/team-slug</span>.</p>
          {ROLES.map((r) => (
            <div className="field" key={r}>
              <label>{WHO[r]}</label>
              <input value={roles[r] ?? ''} placeholder={EXAMPLE[r]} onChange={(e) => setRoles({ ...roles, [r]: e.target.value })} />
            </div>
          ))}
          <div className="field">
            <label>Everyone else gets</label>
            <select value={fallback} onChange={(e) => setFallback(e.target.value as '' | Role)}>
              <option value="">the default role (new people) / their current role</option>
              <option value="viewer">viewer</option><option value="developer">developer</option>
            </select>
          </div>
          <label className="row"><input type="checkbox" checked={deny} onChange={(e) => setDeny(e.target.checked)} /> Refuse sign-in for people in none of these groups</label>
          <div className="field" style={{ marginTop: 12 }}>
            <label>Groups claim</label>
            <input className="mono" value={claim} onChange={(e) => setClaim(e.target.value)} />
            <div className="hint">The name of the claim that lists groups: <span className="mono">groups</span> for Okta, Keycloak and Entra ID (group claims turned on), <span className="mono">realm_access.roles</span> for Keycloak realm roles.</div>
          </div>
        </div>
        <div className="panel">
          <h2>Teams</h2>
          <p className="hint">Put people into a team when they are in a group. People leave a mapped team when they leave the group. Create teams on the Access page.</p>
          {data?.teams.length ? data.teams.map((t) => (
            <div className="field" key={t}>
              <label>{t}</label>
              <input value={teams[t] ?? ''} placeholder="groups, comma-separated" onChange={(e) => setTeams({ ...teams, [t]: e.target.value })} />
            </div>
          )) : <p className="hint">No teams yet.</p>}

          <h2 style={{ marginTop: 20 }}>Projects</h2>
          <p className="hint">Give a group a role in a project. People get it when they sign in while in the group, and lose it when they leave. A role an admin gave by hand is never replaced.</p>
          {rules.map((r, i) => (
            <div className="row" key={i} style={{ flexWrap: 'nowrap', marginBottom: 6 }}>
              <input style={{ flex: 1 }} placeholder="group" value={r.group} onChange={(e) => setRules(rules.map((x, j) => (j === i ? { ...x, group: e.target.value } : x)))} />
              <select value={r.project_id} onChange={(e) => setRules(rules.map((x, j) => (j === i ? { ...x, project_id: e.target.value ? Number(e.target.value) : '' } : x)))}>
                <option value="">project…</option>
                {data?.projects.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select>
              <select value={r.role} onChange={(e) => setRules(rules.map((x, j) => (j === i ? { ...x, role: e.target.value as Role } : x)))}>
                <option value="viewer">viewer</option><option value="steward">steward</option><option value="developer">developer</option><option value="admin">admin</option>
              </select>
              <button className="ghost" onClick={() => setRules(rules.filter((_, j) => j !== i))}>Remove</button>
            </div>
          ))}
          <button onClick={() => setRules([...rules, { group: '', project_id: '', role: 'developer' }])}>Add project rule</button>

          <h2 style={{ marginTop: 20 }}>Try it</h2>
          <div className="row" style={{ flexWrap: 'nowrap' }}>
            <input style={{ flex: 1 }} placeholder="groups a person has, e.g. eng, fin-data" value={try_} onChange={(e) => setTry(e.target.value)} />
            <button onClick={check}>Check</button>
          </div>
          {preview && (
            <p style={{ marginTop: 8 }}>
              {preview.denied ? <span className="badge b-bad">cannot sign in</span> : <>Role <span className="badge b-accent">{preview.role ?? 'unchanged'}</span></>}
              {' '}{preview.projects && Object.keys(preview.projects).length ? <>· projects {Object.entries(preview.projects).map(([id, r]) => <span key={id} className="badge" style={{ marginRight: 4 }}>{data?.projects.find((p) => String(p.id) === id)?.name ?? id}: {r}</span>)} </> : null}
              {preview.teams.length ? <>· teams {preview.teams.map((t) => <span key={t} className="badge" style={{ marginRight: 4 }}>{t}</span>)}</> : null}
            </p>
          )}
          {!!data?.groups_seen.length && (
            <>
              <h2 style={{ marginTop: 20 }}>Groups seen at sign-in</h2>
              <div>{data.groups_seen.map((g) => <span key={g} className="badge mono" style={{ marginRight: 4 }}>{g}</span>)}</div>
            </>
          )}
          {data && <p className="hint" style={{ marginTop: 12 }}>{data.managed_users} people have their role managed by sign-in. {data.pinned_users} are pinned: an admin set their role by hand, so groups only manage their teams. Change that on the Users page.</p>}
        </div>
      </div>
    </>
  )
}
