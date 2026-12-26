import { Fragment, useEffect, useState } from 'react'
import { api } from '../api'
import { useSession } from '../components/auth'
import { Empty, ErrorBox, useApi, Pending } from '../components/common'

interface Settings {
  rate_per_min: number; token_rate_per_min: number; max_concurrent_runs: number; max_runs_per_day: number
  max_runs_per_user_per_day: number; max_run_minutes: number; monthly_budget: number; warn_at_pct: number
  budget_action: 'warn' | 'block'; budget_applies_to_jobs: boolean
}
interface ProjectUsage {
  project_id: number; project: string; limits: Settings; overrides: Partial<Settings>
  runs_active: number; runs_24h: number; runs_24h_interactive: number; by_user_24h: { username: string; runs: number }[]
  month_spend: number; budget_used_pct: number | null; budget_state: 'ok' | 'warning' | 'over'
}
interface Limits { settings: Settings; projects: ProjectUsage[] }

const NUMS: [keyof Settings, string, string][] = [
  ['max_concurrent_runs', 'Runs at once', 'Queued or running runs in a project'],
  ['max_runs_per_day', 'Runs a day', 'Started in the last 24 hours, by people and pull request checks'],
  ['max_runs_per_user_per_day', 'Runs a day per person', ''],
  ['max_run_minutes', 'Longest run (minutes)', 'A run that takes longer is stopped'],
  ['monthly_budget', 'Monthly budget', 'Warehouse spend for the month, from the Cost page rates'],
  ['warn_at_pct', 'Warn at (%)', ''],
]

export default function LimitsPage() {
  const { me, can } = useSession()
  const ok = can('admin') && me.auth_enabled
  const { data, error: loadError, reload } = useApi<Limits>(ok ? '/api/limits' : null)
  const [g, setG] = useState<Partial<Settings>>({})
  const [edit, setEdit] = useState<number | null>(null)
  const [p, setP] = useState<Partial<Settings>>({})
  const [error, setError] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  useEffect(() => { if (data) setG(data.settings) }, [data])
  if (!me.auth_enabled) return <Empty>Sign-in is turned off on this server.</Empty>
  if (!ok) return <Empty>Only admins can set usage limits.</Empty>

  const send = async (url: string, body: Partial<Settings>, done: string) => {
    setError(null)
    setMsg(null)
    try {
      await api.put(url, body)
      setMsg(done)
      setEdit(null)
      reload()
    } catch (e) {
      setError((e as Error).message)
    }
  }
  const num = (obj: Partial<Settings>, set: (v: Partial<Settings>) => void, key: keyof Settings, placeholder?: string) => (
    <input type="number" min={0} style={{ width: 110 }} value={(obj[key] as number | undefined) || ''} placeholder={placeholder ?? 'off'}
      onChange={(e) => set({ ...obj, [key]: e.target.value === '' ? 0 : Number(e.target.value) })} />
  )
  const badge = (u: ProjectUsage) => u.budget_state === 'over' ? 'b-bad' : u.budget_state === 'warning' ? 'b-warn' : 'b-ok'

  if (!data) return <Pending error={loadError} />
  return (
    <>
      <div className="page-head"><div><h1>Usage and limits</h1><div className="sub">Keep the warehouse bill, the runners and the API in check. A limit left empty is off.</div></div></div>
      <ErrorBox error={error} />
      {msg && <div className="notice" style={{ marginBottom: 12 }}>{msg}</div>}
      <div className="grid g2" style={{ marginBottom: 16 }}>
        <div className="panel">
          <h2>For every project</h2>
          <p className="hint">A project can set its own values below, which win over these.</p>
          <table>
            <tbody>
              {NUMS.map(([k, label, hint]) => (
                <tr key={k}><td>{label}<div className="hint">{hint}</div></td><td>{num(g, setG, k, k === 'warn_at_pct' ? '80' : undefined)}</td></tr>
              ))}
              <tr><td>When the budget is used up<div className="hint">Block refuses new runs by people and pull request checks</div></td>
                <td><select value={g.budget_action ?? 'warn'} onChange={(e) => setG({ ...g, budget_action: e.target.value as 'warn' | 'block' })}><option value="warn">Only warn</option><option value="block">Block runs</option></select></td></tr>
              <tr><td>Also stop scheduled jobs<div className="hint">Off keeps production running when the budget is over</div></td>
                <td><input type="checkbox" checked={!!g.budget_applies_to_jobs} onChange={(e) => setG({ ...g, budget_applies_to_jobs: e.target.checked })} /></td></tr>
            </tbody>
          </table>
        </div>
        <div className="panel">
          <h2>API</h2>
          <p className="hint">Calls per minute; over the limit the API answers 429 with a Retry-After. Counted per server, so with several replicas the real limit is higher.</p>
          <table>
            <tbody>
              <tr><td>People in the browser<div className="hint">Per person. The app polls, so keep this generous (300+)</div></td><td>{num(g, setG, 'rate_per_min')}</td></tr>
              <tr><td>API tokens<div className="hint">Per token: Airflow, CI, scripts</div></td><td>{num(g, setG, 'token_rate_per_min')}</td></tr>
            </tbody>
          </table>
          <button className="primary" style={{ marginTop: 12 }} onClick={() => send('/api/limits', g, 'Limits saved.')}>Save limits</button>
        </div>
      </div>
      <div className="panel">
        <h2>Projects</h2>
        <table>
          <thead><tr><th>Project</th><th>Now</th><th>Last 24 hours</th><th>This month</th><th /></tr></thead>
          <tbody>
            {data?.projects.map((u) => (
              <Fragment key={u.project_id}>
                <tr>
                  <td><b>{u.project}</b>{!!Object.keys(u.overrides).length && <span className="badge" style={{ marginLeft: 6 }}>own limits</span>}</td>
                  <td>{u.runs_active} running{u.limits.max_concurrent_runs ? ` of ${u.limits.max_concurrent_runs}` : ''}</td>
                  <td>{u.runs_24h} runs{u.limits.max_runs_per_day ? ` (${u.runs_24h_interactive} of ${u.limits.max_runs_per_day} counted)` : ''}
                    <div className="hint">{u.by_user_24h.slice(0, 3).map((x) => `${x.username} ${x.runs}`).join(' · ')}</div></td>
                  <td>{u.limits.monthly_budget ? <><span className={`badge ${badge(u)}`}>{u.month_spend.toLocaleString()} of {u.limits.monthly_budget.toLocaleString()}</span> {u.budget_used_pct}%</> : u.month_spend.toLocaleString()}</td>
                  <td style={{ textAlign: 'right' }}><button className="ghost" onClick={() => { setEdit(edit === u.project_id ? null : u.project_id); setP(u.overrides) }}>Set limits</button></td>
                </tr>
                {edit === u.project_id && (
                  <tr>
                    <td colSpan={5}>
                      <div className="row" style={{ alignItems: 'flex-end' }}>
                        {NUMS.map(([k, label]) => <div className="field" key={k}><label>{label}</label>{num(p, setP, k, String(u.limits[k] || 'off'))}</div>)}
                        <div className="field"><label>Over budget</label>
                          <select value={p.budget_action ?? ''} onChange={(e) => setP({ ...p, budget_action: (e.target.value || undefined) as 'warn' | 'block' | undefined })}>
                            <option value="">like global</option><option value="warn">warn</option><option value="block">block</option>
                          </select></div>
                        <button className="primary" onClick={() => send(`/api/projects/${u.project_id}/limits`, p, `Limits for ${u.project} saved.`)}>Save</button>
                      </div>
                    </td>
                  </tr>
                )}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}
