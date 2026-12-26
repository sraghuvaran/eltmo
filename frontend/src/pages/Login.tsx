import { useState } from 'react'
import { api, type Me } from '../api'

export default function Login({ me, onDone }: { me: Me; onDone: () => void }) {
  const setup = me.needs_setup
  const params = new URLSearchParams(window.location.search)
  const [form, setForm] = useState({ username: '', password: '', name: '', email: '', code: '' })
  const [error, setError] = useState<string | null>(params.get('error'))
  const [busy, setBusy] = useState(false)
  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [k]: e.target.value })

  const submit = async (e: React.FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await api.post(setup ? '/api/auth/setup' : '/api/auth/login', form)
      if (window.location.pathname === '/login') window.history.replaceState(null, '', '/')
      onDone()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (me.public_demo) return <DemoDoor onDone={onDone} />

  return (
    <div className="login">
      <form className="panel login-card" onSubmit={submit}>
        <div className="brand"><img src="/mark.svg" alt="" /> Eltmo</div>
        <h1>{setup ? 'Create the first admin' : 'Sign in'}</h1>
        <p className="sub">
          {setup
            ? 'Nobody has signed in to this server yet. The account you create here manages users, projects and jobs.'
            : 'Build, explore and run your dbt projects with your team.'}
        </p>
        {error && <div className="error">{error}</div>}
        {!setup && me.providers.map((p) => (
          <a key={p.id} className="button sso" href={`/api/auth/oauth/${p.id}/start`}>Continue with {p.label}</a>
        ))}
        {!setup && me.providers.length > 0 && me.password_login && <div className="or"><span>or</span></div>}
        {(setup || me.password_login) && (
          <>
            {setup && me.setup_code_needed && (
              <div className="field"><label htmlFor="setup-code">Setup code</label>
                <input id="setup-code" className="mono" autoFocus autoComplete="off" value={form.code} onChange={set('code')} required placeholder="XXXXX-XXXXX-XXXXX-XXXXX" />
                <div className="hint">Eltmo wrote it to the server's log when it started, so that only the person who runs the server can create the first admin.</div>
              </div>
            )}
            <div className="field"><label>Username</label><input autoFocus={!me.setup_code_needed} autoComplete="username" value={form.username} onChange={set('username')} required /></div>
            {setup && (
              <>
                <div className="field"><label>Full name</label><input value={form.name} onChange={set('name')} /></div>
                <div className="field"><label>Email</label><input type="email" value={form.email} onChange={set('email')} /></div>
              </>
            )}
            <div className="field">
              <label>Password</label>
              <input type="password" autoComplete={setup ? 'new-password' : 'current-password'} value={form.password} onChange={set('password')} required minLength={setup ? 10 : undefined} />
              {setup && <div className="hint">At least 10 characters.</div>}
            </div>
            <button className="primary" disabled={busy} style={{ width: '100%' }}>{setup ? 'Create admin and sign in' : 'Sign in'}</button>
          </>
        )}
      </form>
    </div>
  )
}

/** The first page of a public demo: no account, one button. */
function DemoDoor({ onDone }: { onDone: () => void }) {
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const enter = async () => {
    setBusy(true)
    setError(null)
    try {
      await api.post('/api/auth/demo')
      if (window.location.pathname === '/login') window.history.replaceState(null, '', '/')
      onDone()
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }
  return (
    <div className="login">
      <div className="panel login-card">
        <div className="brand"><img src="/mark.svg" alt="" /> Eltmo</div>
        <h1>Try Eltmo</h1>
        <p className="sub">Look around the dbt project of a made-up shop: its tables, lineage, tests and daily runs. Query the data and make charts. You need no account.</p>
        {error && <div className="error">{error}</div>}
        <button className="primary" disabled={busy} onClick={enter} style={{ width: '100%' }}>Look around</button>
        <p className="hint">Changing code and running jobs is off here. What you type into queries is kept for a few hours, so leave private data out.</p>
      </div>
    </div>
  )
}
