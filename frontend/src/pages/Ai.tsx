import { useState } from 'react'
import { api } from '../api'
import { forgetAi } from '../components/ai'
import { AiConnection, AiUsageTable, count, type AiConnectionSettings, type AiUsage } from '../components/AiConnection'
import { ErrorBox, Pending, useApi } from '../components/common'

interface Settings extends AiConnectionSettings {
  enabled: boolean; missing: string | null; features: Record<string, boolean>; feature_names: Record<string, string>
  min_role: string; monthly_tokens: number; used_this_month: number; usage: AiUsage[]
}
const WHO: [string, string][] = [['consumer', 'Everyone'], ['viewer', 'Viewers and up'], ['steward', 'Data stewards and up'], ['developer', 'Developers and up'], ['admin', 'Admins only']]

/** The one place to turn AI on or off, and to say whose model it uses. */
export default function AiPage() {
  const { data: s, error: loadError, setData, reload } = useApi<Settings>('/api/ai-settings')
  const [error, setError] = useState<string | null>(null)
  if (!s) return <Pending error={loadError} />
  const put = async (body: Partial<Pick<Settings, 'enabled' | 'features' | 'min_role' | 'monthly_tokens'>>) => {
    setError(null)
    setData({ ...s, ...body, features: { ...s.features, ...body.features } }) // at once; the server's answer follows
    try { setData(await api.put<Settings>('/api/ai-settings', body)); forgetAi() } catch (e) { setError((e as Error).message); setData(s) }
  }
  const state = !s.enabled ? 'Off. Nothing is sent to an AI provider, and nobody sees the AI buttons.'
    : s.missing ? `On, but not ready: ${s.missing[0].toLowerCase()}${s.missing.slice(1)} below. Projects with their own provider can use it already.`
    : `On, with ${s.model} from ${s.provider === 'custom' ? new URL(s.base_url).hostname : s.providers[s.provider].label}.`
  return (
    <>
      <div className="page-head"><div><h1>AI</h1><div className="sub">Connect your own AI provider. Eltmo has no model of its own, and the bill comes from your provider.</div></div></div>
      <ErrorBox error={error} />
      <div className="panel ai-main" style={{ marginBottom: 16 }}>
        <label className="ai-switch"><input type="checkbox" role="switch" checked={s.enabled} onChange={(e) => void put({ enabled: e.target.checked })} /><span className="ai-track" /><b>AI in Eltmo</b></label>
        <span className="sub" role="status">{state}</span>
      </div>
      <div className="grid g2" style={{ marginBottom: 16 }}>
        <div className="panel">
          <h2>Your provider</h2>
          <AiConnection url="/api/ai-settings" saved={s} vault onSaved={() => { forgetAi(); void reload() }} />
          <p className="hint" style={{ marginTop: 14 }}>A project can use its own provider, or turn AI off for itself, in its Settings.</p>
        </div>
        <div className="panel">
          <h2>What it may do</h2>
          <div className="ai-features">
            {Object.entries(s.feature_names).map(([k, name]) => <label key={k}><input type="checkbox" checked={s.features[k]} onChange={(e) => void put({ features: { [k]: e.target.checked } })} />{name}</label>)}
          </div>
          <div className="field"><label htmlFor="ai-who">Who may use it</label>
            <select id="ai-who" value={s.min_role} onChange={(e) => void put({ min_role: e.target.value })}>{WHO.map(([k, label]) => <option key={k} value={k}>{label}</option>)}</select>
            <div className="hint">Changing files stays with developers, whatever you pick.</div></div>
          <div className="field"><label htmlFor="ai-limit">Tokens a month</label>
            <input id="ai-limit" type="number" min={0} style={{ width: 160 }} key={s.monthly_tokens} defaultValue={s.monthly_tokens || ''} placeholder="no limit" onBlur={(e) => { const n = Math.floor(Number(e.target.value) || 0); if (n !== s.monthly_tokens) void put({ monthly_tokens: n }) }} />
            <div className="hint">{count(s.used_this_month)} used this month. At the limit AI stops until the next month.</div></div>
          <h3>What your provider gets to see</h3>
          <ul className="ai-list">
            <li>The question, the file or the failed run it is about, and names, types and descriptions of models and metrics.</li>
            <li>Never rows of data, seed files, connection files or stored secrets. Values quoted in an error message are taken out where Eltmo recognizes them.</li>
            <li>Nothing is saved, run or sent on by itself: a person accepts every change.</li>
          </ul>
        </div>
      </div>
      <div className="panel"><h2>Used this month</h2><AiUsageTable rows={s.usage} byProject /></div>
    </>
  )
}
