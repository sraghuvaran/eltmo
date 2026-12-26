import { useOutletContext } from 'react-router-dom'
import type { Project } from '../api'
import { useSession } from './auth'

/**
 * Whether the caller can change files in this project right now, and if not, why.
 * Files (contracts, pipelines, models) are edited in the person's own workspace, so a
 * viewer and a staging or production view make them read-only.
 */
export function useFileEditing(): { canEdit: boolean; reason: string | null } {
  const { can } = useSession()
  const { project } = useOutletContext<{ project?: Project }>() ?? {}
  if (!can('developer') && can('steward')) return { canEdit: false, reason: 'This is kept in a file that developers change, so you cannot edit or delete it here.' }
  if (!can('developer')) return { canEdit: false, reason: 'You have view-only access to this project, so you cannot edit or delete here.' }
  if (project?.read_only) {
    const env = project.environment?.name ?? 'This environment'
    return { canEdit: false, reason: `${env} is read-only. Pick Development at the top right to edit on your own branch; changes reach ${env} by pull request.` }
  }
  return { canEdit: true, reason: null }
}

export function EditNotice({ reason }: { reason: string | null }) {
  return reason ? <div className="notice" role="status" style={{ marginBottom: 12 }}>{reason}</div> : null
}
