import { useEffect, useState } from 'react'
import { getEnv, setEnv, type EnvKind } from '../api'

// pages already switched once in this visit: if the person then picks another environment, it is left alone
const switched = new Map<string, string>()

/**
 * A job or job run belongs to one environment. Opening it switches the environment picker there (once), so the
 * top bar, the banner and the Run buttons all speak about the same environment. If the person picks another
 * environment afterwards, the page says so and offers to switch back.
 */
export function FollowEnv({ projectId, env, what, pageKey }: {
  projectId: string
  env: { id: number; name: string; kind: EnvKind } | null | undefined
  what: string
  pageKey: string
}) {
  const target = env ? (env.kind === 'development' ? '' : String(env.id)) : null
  const [, bump] = useState(0)
  const picked = getEnv(projectId)
  useEffect(() => {
    if (target === null || picked === target || switched.has(pageKey)) return
    switched.set(pageKey, picked)
    setEnv(projectId, target, { auto: true })
    bump((n) => n + 1)
  }, [target, picked, pageKey, projectId])
  if (!env || target === null) return null
  if (picked !== target) {
    return (
      <div className="notice" style={{ marginBottom: 12, display: 'flex', gap: 10, alignItems: 'center', flexWrap: 'wrap' }} data-testid="env-mismatch">
        <span>This {what} is in <b>{env.name}</b>; the environment picker shows another environment.</span>
        <button onClick={() => setEnv(projectId, target)}>Switch to {env.name}</button>
      </div>
    )
  }
  return switched.has(pageKey) && switched.get(pageKey) !== target
    ? <div className="hint" style={{ marginBottom: 8 }} data-testid="env-switched">Switched the environment picker to {env.name} to show this {what}.</div>
    : null
}
