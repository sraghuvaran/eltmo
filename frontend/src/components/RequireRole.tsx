import { Navigate, useOutletContext, useParams } from 'react-router-dom'
import type { Role } from '../api'
import { useSession } from './auth'

/** Keeps a page for people with at least `need` in the current project (or globally); anyone else lands on the home page. */
export function RequireRole({ need, allowConsumer, children }: { need: Role; allowConsumer?: boolean; children: React.ReactNode }) {
  const { can } = useSession()
  const { projectId } = useParams()
  const { project } = useOutletContext<{ project?: { id: number } }>() ?? {}
  // in a project the role comes from the project, so wait until it has loaded
  if (projectId && String(project?.id) !== projectId) return <p className="hint" style={{ margin: 16 }}>Opening the project…</p>  // a first visit sets up the workspace, which takes a few seconds
  // a Consumer is below Viewer in rank, but may use the pages built for them (read-only SQL)
  const ok = can(need) || (!!allowConsumer && can('consumer') && !can('viewer'))
  if (!ok) return <Navigate to={projectId ? `/p/${projectId}/overview` : '/'} replace />
  return <>{children}</>
}
