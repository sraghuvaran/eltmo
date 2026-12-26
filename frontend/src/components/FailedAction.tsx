import { useEffect, useState } from 'react'

/** The last resort for a button whose request failed and whose page did not show it: without this the click
 * looks like it did nothing. */
export default function FailedAction() {
  const [message, setMessage] = useState<string | null>(null)
  useEffect(() => {
    const show = (e: PromiseRejectionEvent) => {
      if (e.reason instanceof Error && e.reason.name === 'ApiError') setMessage(e.reason.message)
    }
    window.addEventListener('unhandledrejection', show)
    return () => window.removeEventListener('unhandledrejection', show)
  }, [])
  useEffect(() => {
    if (!message) return
    const t = setTimeout(() => setMessage(null), 10_000)
    return () => clearTimeout(t)
  }, [message])
  if (!message) return null
  return (
    <div className="error" role="alert" style={{ position: 'fixed', right: 20, bottom: 20, zIndex: 1000, maxWidth: 420, boxShadow: '0 6px 24px rgba(0,0,0,.18)' }}>
      {message} <button className="link" aria-label="Dismiss" onClick={() => setMessage(null)}>✕</button>
    </div>
  )
}
