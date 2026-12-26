import { useEffect, useRef, useState } from 'react'
import { Button } from './ui'

type Phase = 'draining' | 'locked' | null

/** Tells everybody that Eltmo is being upgraded, and offers a reload when it is over. It never reloads by itself:
 *  somebody may have unsaved text in an editor. */
export default function UpgradeBanner() {
  const [phase, setPhase] = useState<Phase>(null)
  const [away, setAway] = useState(false)
  const [over, setOver] = useState(false)
  const was = useRef<Phase>(null)
  useEffect(() => {
    let live = true
    let timer: ReturnType<typeof setTimeout>
    const look = async () => {
      try {
        const res = await fetch('/api/health')
        if (!res.ok) throw new Error(res.statusText)
        const next = ((await res.json()).upgrading ?? null) as Phase
        if (!live) return
        if (was.current === 'locked' && !next) setOver(true)
        if (next) setOver(false)
        was.current = next
        setPhase(next)
        setAway(false)
      } catch {
        if (live && was.current) setAway(true) // expected: the server restarts during an upgrade
      }
      if (live) timer = setTimeout(look, was.current ? 5000 : 20000)
    }
    look()
    return () => { live = false; clearTimeout(timer) }
  }, [])
  if (!phase && !over) return null
  return (
    <div className="upgrade-banner" role="status">
      {over ? <>Eltmo was upgraded or restarted. Save your work, then reload. <Button size="sm" onClick={() => window.location.reload()}>Reload</Button></>
        : away ? 'Eltmo is restarting and will be back in a moment. Keep this page open if you have unsaved work.'
          : phase === 'locked' ? 'Eltmo is being upgraded. You can look around, but nothing can be saved for a few minutes. Keep this page open if you have unsaved work.'
            : 'Eltmo will be upgraded when the running jobs finish. Save your work now. New runs start after the upgrade.'}
    </div>
  )
}
