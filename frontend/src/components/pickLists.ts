import type { ComboOption } from './Combobox'
import { useSession } from './auth'
import { useApi } from './common'

export interface PickLists {
  people: ComboOption[]
  teams: string[]
  owners: string[]
  domains: string[]
  models: string[]
  sources: string[]
  columns: Record<string, string[]>
  connections: string[]
}

/** What the app already knows (people, teams, owners, domains, models, sources, columns, connections), for pickers. */
export function usePickLists(projectId: string | number | undefined): PickLists | null {
  const { can } = useSession()  // a Consumer changes nothing, so there is nothing to pick
  return useApi<PickLists>(projectId && can('viewer') ? `/api/projects/${projectId}/pick-lists` : null).data
}

export const opts = (values: string[] | undefined, hint?: string): ComboOption[] => (values ?? []).map((v) => ({ value: v, label: v, hint }))

/** People first (shown by name, saved as email), then owner values already used in the project that are not people. */
export function ownerOptions(p: PickLists | null): ComboOption[] {
  if (!p) return []
  const known = new Set(p.people.map((x) => x.value))
  return [...p.people, ...opts(p.owners.filter((o) => !known.has(o)), 'used in this project')]
}
