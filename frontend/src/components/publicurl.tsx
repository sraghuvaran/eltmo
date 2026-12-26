import { useState } from 'react'
import { api } from '../api'
import { useSession } from './auth'
import { ErrorBox, useApi } from './common'

export interface PublicUrlInfo { value: string; source: 'app' | 'env' | 'default'; env_value: string | null }
interface SettingsLite { public_url: PublicUrlInfo }

const SOURCE: Record<string, string> = {
  app: 'set here',
  env: 'from the ELTMO_PUBLIC_URL variable',
  default: 'not set yet, so Eltmo assumes http://localhost:8000',
}

/** Edit the address people use to open Eltmo. Shown in Settings and in the first-run guide. */
export function PublicUrlPanel({ compact = false }: { compact?: boolean }) {
  const { data, setData } = useApi<SettingsLite>('/api/settings')
  const [draft, setDraft] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notes, setNotes] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  if (!data) return null
  const info = data.public_url
  const here = window.location.origin
  const value = draft ?? info.value
  const save = async (next: string) => {
    setBusy(true); setError(null)
    try {
      const out = await api.put<SettingsLite & { public_url_notes: string[] }>('/api/settings', { public_url: next })
      setData(out)
      setNotes(out.public_url_notes ?? [])
      setDraft(null)
      window.dispatchEvent(new Event('eltmo:public-url'))
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={compact ? '' : 'panel'}>
      {!compact && <h2>Address of this Eltmo</h2>}
      <p className="hint">
        The web address people type to open Eltmo. It is used for sign-in redirects, the GitHub App, webhooks and the links in
        alerts and emails. Currently <span className="mono">{info.value}</span> ({SOURCE[info.source]}).
      </p>
      <ErrorBox error={error} />
      <div className="field">
        <label htmlFor="public-url">Public URL</label>
        <div className="row" style={{ flexWrap: 'nowrap' }}>
          <input id="public-url" style={{ flex: 1 }} value={value} placeholder="https://eltmo.example.com" onChange={(e) => setDraft(e.target.value)} />
          <button className="primary" disabled={busy || draft === null || draft.trim() === info.value} onClick={() => save(value)}>Save</button>
          {info.source === 'app' && <button className="ghost" disabled={busy} onClick={() => save('')} title="Go back to the ELTMO_PUBLIC_URL variable">Reset</button>}
        </div>
        {here !== info.value && (
          <div className="hint">
            You are browsing at <span className="mono">{here}</span>.{' '}
            <button className="ghost" type="button" disabled={busy} onClick={() => save(here)}>Use this address</button>
          </div>
        )}
      </div>
      {notes.length > 0 && (
        <div className="notice">
          <b>Address changed. Things to update:</b>
          <ul>{notes.map((n) => <li key={n}>{n}</li>)}</ul>
        </div>
      )}
    </div>
  )
}

/** Shown to admins at the top of the app while the saved address does not match the one they are using. */
export function PublicUrlBanner() {
  const { can } = useSession()
  const admin = can('admin')
  const { data, setData } = useApi<SettingsLite>(admin ? '/api/settings' : null)
  const [busy, setBusy] = useState(false)
  const here = window.location.origin
  const seen = `eltmo.publicurl.dismissed.${here}`
  const [gone, setGone] = useState(() => !!localStorage.getItem(seen))
  if (!admin || !data || gone || data.public_url.value === here || data.public_url.source === 'app') return null
  // a local run on another port than 8000 (dev server) is not worth a warning
  if (/^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/.test(here) && data.public_url.source === 'default') return null
  return (
    <div className="notice" role="status" style={{ margin: '0 0 12px', display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
      <span style={{ flex: 1 }}>
        Eltmo thinks its address is <span className="mono">{data.public_url.value}</span>, but you opened it at <span className="mono">{here}</span>.
        Sign-in redirects, GitHub setup and alert links use the first one.
      </span>
      <button className="primary" disabled={busy} onClick={async () => {
        setBusy(true)
        try { setData(await api.put<SettingsLite>('/api/settings', { public_url: here })) } finally { setBusy(false) }
      }}>Use {here}</button>
      <button className="ghost" onClick={() => { localStorage.setItem(seen, '1'); setGone(true) }}>Not now</button>
    </div>
  )
}
