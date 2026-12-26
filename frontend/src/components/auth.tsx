import { createContext, useContext } from 'react'
import type { Me, Role, User } from '../api'

export const RANK: Record<Role | 'none', number> = { none: 0, consumer: 1, viewer: 2, steward: 3, developer: 4, admin: 5 }

/** Whether a role (in a project or environment) is at least `need`. */
export function roleAtLeast(role: Role | 'none' | undefined | null, need: Role): boolean {
  return RANK[role ?? 'none'] >= RANK[need]
}

export interface Session {
  me: Me
  user: User
  can: (role: Role) => boolean
  /** The same question answered by the person's role in the whole project, for settings that do not follow the environment picker. */
  canProject: (role: Role) => boolean
  refresh: () => void
}

export const SessionContext = createContext<Session | null>(null)

export function useSession(): Session {
  const s = useContext(SessionContext)
  if (!s) throw new Error('useSession outside SessionContext')
  return s
}

export function makeSession(me: Me, refresh: () => void): Session {
  const user: User = me.user ?? {
    id: null, username: 'local', name: 'Local user', email: null, role: 'admin', provider: 'none', github_login: null,
  }
  const can = (role: Role) => !me.auth_enabled || RANK[user.role] >= RANK[role]
  return { me, user, refresh, can, canProject: can }
}

export const ROLE_HELP: Record<Role, string> = {
  consumer: 'Business user: browse the catalog, lineage, dashboards and metrics, and run read-only SQL, on Production only',
  viewer: 'Browse the catalog, lineage, runs and observability, and run read-only SQL',
  steward: 'Data steward: also edit owners, certification, PII tags, data product status and the glossary in any environment, Production included, with no access to code',
  developer: 'Also edit code, run dbt and use Git in their own workspace, and trigger jobs',
  admin: 'Also manage projects, connections, jobs, users and the audit log',
}

/** The session with `can` answering for the caller's role in the current project and environment. */
export function scopedSession(s: Session, role: Role | 'none' | undefined, projectRole?: Role | 'none' | undefined): Session {
  if (!s.me.auth_enabled || !role) return s
  return { ...s, can: (need) => roleAtLeast(role, need), canProject: (need) => roleAtLeast(projectRole ?? role, need) }
}
