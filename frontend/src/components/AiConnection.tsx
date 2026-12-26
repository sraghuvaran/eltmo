import { useEffect, useState } from 'react'
import { api } from '../api'
import { forgetAi } from './ai'
import { ErrorBox } from './common'

export interface AiProvider {
  label: string; suggested?: string; key_url?: string; place?: string; place_hint?: string; model_hint?: string
  address?: boolean; address_hint?: string; key_optional?: boolean; lists_models?: boolean
}
export interface AiConnectionSettings { provider: string; model: string; base_url: string; place: string; has_key: boolean; providers: Record<string, AiProvider> }
export interface AiUsage { project: string | null; username: string | null; feature_name: string; model: string; requests: number; failed: number; input_tokens: number; output_tokens: number }
export const count = (n: number) => n.toLocaleString()

/** Provider, key and model, with a test before it is saved. `url` is where these settings live: the installation's or a project's. */
export function AiConnection({ url, saved, vault, onSaved }: { url: string; saved: AiConnectionSettings; vault?: boolean; onSaved: () => void }) {
  const [form, setForm] = useState({ provider: saved.provider, model: saved.model, base_url: saved.base_url, place: saved.place })
  const [key, setKey] = useState('')
  const [models, setModels] = useState<string[] | null>(null)
  const [busy, setBusy] = useState<'test' | 'models' | 'save' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  useEffect(() => { setForm({ provider: saved.provider, model: saved.model, base_url: saved.base_url, place: saved.place }) }, [saved.provider, saved.model, saved.base_url, saved.place])
  const kind = saved.providers[form.provider]
  const same = form.provider === saved.provider && form.base_url === saved.base_url && form.place === saved.place
  const hasKey = saved.has_key && same
  const set = (more: Partial<typeof form>) => { setForm((f) => ({ ...f, ...more })); setSaid(null); setError(null) }
  const body = () => ({ ...form, ...(key.trim() ? { key: key.trim() } : {}) })
  const act = async (what: 'test' | 'models' | 'save', fn: () => Promise<string | null>) => {
    setBusy(what); setError(null); setSaid(null)
    try { setSaid(await fn()) } catch (e) { setError((e as Error).message) } finally { setBusy(null) }
  }
  const test = () => act('test', async () => `It answered in ${(await api.post<{ seconds: number }>(`${url}/test`, body())).seconds} seconds.`)
  const list = () => act('models', async () => {
    const found = await api.post<string[]>(`${url}/models`, body())
    setModels(found)
    return found.length ? null : 'This provider does not list its models. Type the name.'
  })
  const save = () => act('save', async () => { await api.put(url, body()); setKey(''); onSaved(); return 'Saved.' })
  const id = (n: string) => `ai-${url.includes('/projects/') ? 'project-' : ''}${n}`
  const keyed = !!kind && (hasKey || !!key.trim() || !!kind.key_optional), placed = !kind?.place || !!form.place.trim(), addressed = !kind?.address || !!form.base_url.trim()
  return (
    <>
      <div className="field"><label htmlFor={id('provider')}>Provider</label>
        <select id={id('provider')} value={form.provider} onChange={(e) => { setModels(null); setKey(''); set({ provider: e.target.value, model: e.target.value === saved.provider ? saved.model : saved.providers[e.target.value]?.suggested ?? '' }) }}>
          <option value="">Pick one</option>
          {Object.entries(saved.providers).map(([k, p]) => <option key={k} value={k}>{p.label}</option>)}
        </select>
      </div>
      {kind && (
        <>
          {kind.address && <div className="field"><label htmlFor={id('address')}>Address</label><input id={id('address')} value={form.base_url} placeholder="https://" onChange={(e) => set({ base_url: e.target.value })} /><div className="hint">{kind.address_hint}</div></div>}
          {kind.place && <div className="field"><label htmlFor={id('place')}>{kind.place}</label><input id={id('place')} value={form.place} onChange={(e) => set({ place: e.target.value })} /><div className="hint">{kind.place_hint}</div></div>}
          <div className="field"><label htmlFor={id('key')}>API key {hasKey && <span className="badge b-ok">saved</span>}</label>
            <input id={id('key')} type="password" autoComplete="off" value={key} placeholder={hasKey ? 'Paste a new key to replace it' : kind.key_optional ? 'Leave empty if it needs none' : ''} onChange={(e) => { setKey(e.target.value); setSaid(null); setError(null) }} />
            <div className="hint">
              {kind.key_url && <><a href={kind.key_url} target="_blank" rel="noopener noreferrer">Create a key</a>. </>}
              Stored encrypted and never shown again.{vault && ' A vault reference works too, like ${vault:secret/ai#key}.'}
              {saved.has_key && !same && ' The saved key belongs to the previous provider or address, so enter one for this.'}
            </div>
          </div>
          <div className="field"><label htmlFor={id('model')}>Model</label>
            <div className="row" style={{ flexWrap: 'nowrap' }}>
              <input id={id('model')} style={{ flex: 1 }} list={id('models')} value={form.model} onChange={(e) => set({ model: e.target.value })} />
              {kind.lists_models !== false && <button type="button" disabled={!!busy || !keyed || !placed || !addressed} onClick={() => void list()}>{busy === 'models' ? 'Asking…' : 'List models'}</button>}
            </div>
            <datalist id={id('models')}>{models?.map((m) => <option key={m} value={m} />)}</datalist>
            <div className="hint">{models?.length ? `${models.length} models. Click the field to pick one.` : kind.model_hint ?? 'Pick from the list, or type the name.'}</div>
          </div>
        </>
      )}
      <ErrorBox error={error} />
      {said && <div className="notice" role="status" style={{ marginBottom: 10 }}>{said}</div>}
      {kind && (
        <div className="row">
          <button type="button" className="primary" disabled={!!busy || !form.model.trim() || !keyed || !placed || !addressed} onClick={() => void save()}>{busy === 'save' ? 'Saving…' : 'Save'}</button>
          <button type="button" disabled={!!busy || !form.model.trim() || !keyed || !placed || !addressed} onClick={() => void test()}>{busy === 'test' ? 'Asking…' : 'Test'}</button>
        </div>
      )}
    </>
  )
}

export function AiUsageTable({ rows, byProject }: { rows: AiUsage[]; byProject?: boolean }) {
  if (!rows.length) return <p className="sub">Nobody has used AI this month.</p>
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{byProject && <th>Project</th>}<th>Person</th><th>Used for</th><th>Model</th><th className="num">Requests</th><th className="num">Tokens sent</th><th className="num">Tokens written</th></tr></thead>
        <tbody>{rows.map((r, i) => (
          <tr key={i}>{byProject && <td>{r.project ?? '-'}</td>}<td>{r.username ?? '-'}</td><td>{r.feature_name}</td><td className="mono">{r.model}</td>
            <td className="num">{count(r.requests)}{r.failed > 0 && <span className="sub"> ({count(r.failed)} without an answer)</span>}</td><td className="num">{count(r.input_tokens)}</td><td className="num">{count(r.output_tokens)}</td></tr>
        ))}</tbody>
      </table>
    </div>
  )
}

/** A project's own choice: follow the installation, no AI, or its own provider. */
export function ProjectAi({ projectId }: { projectId: string }) {
  const url = `/api/projects/${projectId}/ai-settings`
  interface Mine extends AiConnectionSettings { mode: 'inherit' | 'off' | 'own'; enabled: boolean; shared: { provider: string; model: string } | null; missing: string | null; monthly_tokens: number; used_this_month: number; usage: AiUsage[] }
  const [s, setS] = useState<Mine | null>(null)
  const [error, setError] = useState<string | null>(null)
  const load = () => api.get<Mine>(url).then(setS).catch((e: Error) => setError(e.message))
  useEffect(() => { void load() }, [url])  // eslint-disable-line react-hooks/exhaustive-deps
  if (!s) return error ? <div className="panel"><h2>AI</h2><ErrorBox error={error} /></div> : null
  const put = (body: Partial<Pick<Mine, 'mode' | 'monthly_tokens'>>) => {
    setError(null)
    setS({ ...s, ...body }) // at once; the server's answer follows
    api.put<Mine>(url, body).then((next) => { setS(next); forgetAi() }).catch((e: Error) => { setError(e.message); setS(s) })
  }
  const options: [Mine['mode'], string, string][] = [
    ['inherit', 'Use the provider of this installation', s.shared ? `${s.shared.model} from ${s.shared.provider}` : 'An admin has not set one up yet'],
    ['own', 'Use our own provider and key', 'The bill goes to the key you enter here'],
    ['off', 'No AI in this project', 'Nothing of this project is sent to a provider'],
  ]
  return (
    <div className="panel">
      <h2>AI</h2>
      {!s.enabled && <p className="hint">AI is turned off for the whole installation, so nothing below takes effect until an admin turns it on.</p>}
      <ErrorBox error={error} />
      <div role="radiogroup" aria-label="AI in this project" className="ai-modes">
        {options.map(([mode, label, hint]) => (
          <label key={mode}><input type="radio" name="ai-mode" checked={s.mode === mode} onChange={() => put({ mode })} /><span>{label}<span className="hint">{hint}</span></span></label>
        ))}
      </div>
      {s.mode === 'own' && (
        <div style={{ marginTop: 14 }}>
          <AiConnection url={url} saved={s} onSaved={() => void load()} />
          <div className="field" style={{ marginTop: 14 }}><label htmlFor="ai-project-limit">Tokens a month, for this key</label>
            <input id="ai-project-limit" type="number" min={0} style={{ width: 160 }} key={s.monthly_tokens} defaultValue={s.monthly_tokens || ''} placeholder="no limit" onBlur={(e) => { const n = Math.floor(Number(e.target.value) || 0); if (n !== s.monthly_tokens) put({ monthly_tokens: n }) }} />
            <div className="hint">{count(s.used_this_month)} used this month.</div></div>
        </div>
      )}
      {s.mode !== 'off' && s.usage.length > 0 && <><h3 style={{ marginTop: 16 }}>This month</h3><AiUsageTable rows={s.usage} /></>}
    </div>
  )
}
