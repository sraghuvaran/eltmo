import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { ErrorBox, fmtTime, useApi, Pending } from './common'

interface Field {
  name: string; label: string; kind: 'text' | 'secret' | 'int' | 'bool' | 'choice' | 'cron' | 'url' | 'emails'
  hint: string; placeholder: string; options: { value: string; label: string }[]
  value: string; is_set?: boolean; source: 'app' | 'server' | 'default'; on_server: boolean
}
interface SignInTest { ok: boolean; detail: string; username?: string; email?: string | null; role?: string; groups?: string[]; user_id?: number | null; at: string; current: boolean }
interface Provider { redirect_uri: string; ready: boolean; last_test: SignInTest | null }
export interface ServerSettings {
  ignored: boolean; auth_enabled: boolean
  sections: Record<string, { title: string; about: string; fields: Field[] }>
  sign_in: Record<'oidc' | 'github', Provider>
}
const URL_ = '/api/server-settings'

/** One group of server settings with its own Save. Where a value comes from is only said when it is not simply the default. */
function SectionForm({ id, data, setData, onSaved, top, extra }: {
  id: string; data: ServerSettings; setData: (d: ServerSettings) => void; onSaved?: () => void
  top?: React.ReactNode; extra?: (state: { changed: boolean; values: Record<string, string> }) => React.ReactNode
}) {
  const s = data.sections[id]
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const changed = Object.keys(draft).length > 0
  const set = (f: Field, v: string) => {
    setSaid(null); setError(null)
    setDraft((d) => {
      const next = { ...d, [f.name]: v }
      if (v === f.value) delete next[f.name]  // back to what is saved (an emptied secret field: keep the saved secret)
      return next
    })
  }
  const send = async (values: Record<string, string | null>, done: string) => {
    setBusy(true); setError(null); setSaid(null)
    try {
      setData(await api.put<ServerSettings>(URL_, { values }))
      setDraft({}); setSaid(done); onSaved?.()
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const fromApp = s.fields.some((f) => f.source === 'app'), hasServer = s.fields.some((f) => f.on_server)
  const values = Object.fromEntries(s.fields.map((f) => [f.name, draft[f.name] ?? f.value]))
  return (
    <form className="panel" aria-label={s.title} onSubmit={(e) => { e.preventDefault(); void send(draft, 'Saved.') }}>
      <h2>{s.title}</h2>
      {s.about && <p className="hint">{s.about}</p>}
      {top}
      {s.fields.map((f) => {
        const key = `set-${f.name}`, value = values[f.name]
        const from = f.on_server && <span className="hint"> {f.source === 'server' ? `Set on the server (${f.name}). Saving here replaces it.` : `Replaces ${f.name} on the server.`}</span>
        if (f.kind === 'bool') return (
          <div className="field" key={f.name}>
            <label className="row" htmlFor={key}><input id={key} type="checkbox" style={{ width: 'auto' }} checked={value === 'true'} onChange={(e) => set(f, String(e.target.checked))} /> {f.label}</label>
            <div className="hint">{f.hint}{from}</div>
          </div>
        )
        return (
          <div className="field" key={f.name}>
            <label htmlFor={key}>{f.label} {f.kind === 'secret' && f.is_set && <span className="badge b-ok">saved</span>}</label>
            {f.kind === 'choice' ? (
              <select id={key} value={value} onChange={(e) => set(f, e.target.value)}>{f.options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>
            ) : f.kind === 'secret' ? (
              <div className="row" style={{ flexWrap: 'nowrap' }}>
                <input id={key} type="password" autoComplete="new-password" style={{ flex: 1 }} value={value} placeholder={f.is_set ? 'Enter a new one to replace it' : ''} onChange={(e) => set(f, e.target.value)} />
                {f.is_set && <button type="button" className="ghost danger" disabled={busy} onClick={() => void send({ [f.name]: '' }, `${f.label} removed.`)}>Remove</button>}
              </div>
            ) : (
              <input id={key} inputMode={f.kind === 'int' ? 'numeric' : undefined} className={f.kind === 'cron' ? 'mono' : undefined} value={value} placeholder={f.placeholder} onChange={(e) => set(f, e.target.value)} />
            )}
            {(f.hint || from || f.kind === 'secret') && <div className="hint">{f.hint}{f.kind === 'secret' && ' Stored encrypted and never shown again.'}{from}</div>}
          </div>
        )
      })}
      <ErrorBox error={error} />
      {said && <div className="notice" role="status" style={{ marginBottom: 10 }}>{said}</div>}
      <div className="row">
        <button className="primary" disabled={busy || !changed}>{busy ? 'Saving…' : 'Save'}</button>
        {fromApp && <button type="button" className="ghost" disabled={busy} onClick={() => {
          if (window.confirm(`Forget what is saved here for "${s.title}" and use ${hasServer ? 'the values set on the server' : 'the defaults'} again?`))
            void send(Object.fromEntries(s.fields.map((f) => [f.name, null])), hasServer ? 'Using the values set on the server again.' : 'Using the defaults again.')
        }}>{hasServer ? 'Use the server\u2019s values' : 'Reset'}</button>}
      </div>
      {extra?.({ changed, values })}
    </form>
  )
}

function Ignored({ data }: { data: ServerSettings }) {
  if (!data.ignored) return null
  return <div className="notice warn" role="status" style={{ marginBottom: 12 }}>The server is ignoring what is saved here, because ELTMO_IGNORE_SAVED_SETTINGS is on. You can correct the settings now; they count again once that variable is removed and Eltmo is restarted.</div>
}

export function ServerSection({ id, onSaved }: { id: 'email' | 'backups' | 'queries' | 'system'; onSaved?: () => void }) {
  const { data, error, setData } = useApi<ServerSettings>(URL_)
  if (!data) return error ? <div className="panel"><ErrorBox error={error} /></div> : null
  return <SectionForm id={id} data={data} setData={setData} onSaved={onSaved} top={<Ignored data={data} />} extra={id === 'email' ? ({ changed, values }) => <TestEmail ready={!changed && !!values.ELTMO_SMTP_HOST} /> : undefined} />
}

function TestEmail({ ready }: { ready: boolean }) {
  const [to, setTo] = useState('')
  const [state, setState] = useState<{ busy?: boolean; ok?: string; error?: string }>({})
  const send = async () => {
    setState({ busy: true })
    try { await api.post(`${URL_}/test-email`, { to }); setState({ ok: `Sent to ${to}. Check that it arrived.` }) } catch (e) { setState({ error: (e as Error).message }) }
  }
  return (
    <div className="field" style={{ marginTop: 16 }}>
      <label htmlFor="test-email">Send a test email to</label>
      <div className="row" style={{ flexWrap: 'nowrap' }}>
        <input id="test-email" type="email" style={{ flex: 1 }} value={to} onChange={(e) => setTo(e.target.value)} />
        <button type="button" disabled={!ready || !to.trim() || state.busy} onClick={() => void send()}>{state.busy ? 'Sending…' : 'Send'}</button>
      </div>
      {!ready && <div className="hint">Save a mail server first.</div>}
      <ErrorBox error={state.error ?? null} />
      {state.ok && <div className="notice" role="status" style={{ marginTop: 8 }}>{state.ok}</div>}
    </div>
  )
}

const ROLE_LABEL: Record<string, string> = { admin: 'an admin', developer: 'a developer', steward: 'a data steward', viewer: 'a viewer', consumer: 'a consumer' }

function TestResult({ test }: { test: SignInTest }) {
  if (!test.ok) return <div className="notice warn" role="status" style={{ marginTop: 10 }}>The last test sign-in ({fmtTime(test.at)}) did not work: {test.detail}</div>
  return (
    <div className="notice" role="status" style={{ marginTop: 10 }}>
      {test.current ? 'It works.' : 'It worked, but the settings changed since. Test again.'} {fmtTime(test.at)}: <b>{test.username}</b>{test.email ? ` (${test.email})` : ''} {test.user_id ? 'signs in' : 'would get a new account'} as {ROLE_LABEL[test.role ?? ''] ?? test.role}.
      {!test.email && ' The provider sent no verified email, so allowed domains and "Always admins" cannot match.'}
      {!!test.groups?.length && <> Groups: {test.groups.join(', ')}.</>}
      {test.current && test.role !== 'admin' && ' To turn password sign-in off, test with an account that is an admin: add its email to "Always admins", or its group to Admins below.'}
    </div>
  )
}

/** The Sign-in page: providers, who gets in, and a test that signs nobody in. */
export function SignInSettings({ onSaved }: { onSaved: () => void }) {
  const { data, error, setData } = useApi<ServerSettings>(URL_)
  const [params] = useSearchParams()
  const [issuer, setIssuer] = useState<{ busy?: boolean; ok?: boolean; error?: string }>({})
  if (!data) return <Pending error={error} />
  const provider = (id: 'oidc' | 'github') => {
    const p = data.sign_in[id]
    return (
      <SectionForm key={id} id={id} data={data} setData={setData} onSaved={onSaved}
        top={
          <div className="field"><label>Redirect address to enter at the provider</label>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <code style={{ flex: 1, overflowWrap: 'anywhere' }}>{p.redirect_uri}</code>
              <button type="button" className="sm" onClick={() => void navigator.clipboard?.writeText(p.redirect_uri)}>Copy</button>
            </div>
            <div className="hint">
              {id === 'github' ? <>Create an <a href="https://github.com/settings/developers" target="_blank" rel="noopener noreferrer">OAuth app on GitHub</a> with this callback address.</> : 'Create a web application at your provider with this address.'}
              {' '}It follows the public address under <a href="/settings">Settings</a>.
            </div>
          </div>
        }
        extra={({ changed, values }) => (
          <div style={{ marginTop: 16 }}>
            <div className="row">
              {id === 'oidc' && <button type="button" disabled={!values.ELTMO_OIDC_ISSUER || issuer.busy} onClick={async () => {
                setIssuer({ busy: true })
                try { await api.post(`${URL_}/check-issuer`, { issuer: values.ELTMO_OIDC_ISSUER }); setIssuer({ ok: true }) } catch (e) { setIssuer({ error: (e as Error).message }) }
              }}>{issuer.busy ? 'Checking…' : 'Check address'}</button>}
              <button type="button" disabled={changed || !p.ready} onClick={() => window.location.assign(`${URL_}/test-sign-in/${id}`)}>Test sign-in</button>
            </div>
            <div className="hint" style={{ marginTop: 6 }}>{changed ? 'Save first, then test.' : 'A test goes to the provider and back. You stay signed in as you are, and no account is made.'}</div>
            {id === 'oidc' && issuer.ok && <div className="notice" role="status" style={{ marginTop: 8 }}>The provider answered. Save, then test a sign-in.</div>}
            {id === 'oidc' && <ErrorBox error={issuer.error ?? null} />}
            {p.last_test && (p.ready || params.get('tested') === id) && <TestResult test={p.last_test} />}
          </div>
        )} />
    )
  }
  return (
    <>
      <Ignored data={data} />
      <div className="grid g2">
        {provider('oidc')}
        <div className="grid" style={{ alignContent: 'start', marginTop: 0 }}>
          <SectionForm id="access" data={data} setData={setData} onSaved={onSaved} />
          {provider('github')}
        </div>
      </div>
    </>
  )
}

/** Single-user mode to accounts: make the first admin, and require sign-in from then on. */
export function TurnOnSignIn() {
  const [form, setForm] = useState({ username: '', password: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const go = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true); setError(null)
    try { await api.post(`${URL_}/turn-on-sign-in`, form); window.location.assign('/sso') } catch (err) { setError((err as Error).message); setBusy(false) }
  }
  return (
    <form className="panel" aria-label="Sign-in" onSubmit={(e) => void go(e)}>
      <h2>Sign-in</h2>
      <p className="hint">Off: everyone who can open this address is an admin. Turn it on to give people their own accounts and roles, and to use single sign-on. You become the first admin.</p>
      <div className="field"><label htmlFor="first-admin">Username</label><input id="first-admin" autoComplete="username" required value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} /></div>
      <div className="field"><label htmlFor="first-password">Password</label><input id="first-password" type="password" autoComplete="new-password" required minLength={10} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /><div className="hint">At least 10 characters.</div></div>
      <ErrorBox error={error} />
      <button className="primary" disabled={busy}>{busy ? 'Turning on…' : 'Turn on sign-in'}</button>
    </form>
  )
}
