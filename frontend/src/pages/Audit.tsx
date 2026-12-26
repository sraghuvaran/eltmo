import { useState } from 'react'
import type { AuditEntry } from '../api'
import { useSession } from '../components/auth'
import { Empty, fmtTime, useApi, Pending } from '../components/common'
import { ActionBar } from '../components/ui'
import Combobox from '../components/Combobox'

const WHAT: [RegExp, string][] = [
  [/^POST \/api\/auth\/login$/, 'Signed in'],
  [/^POST \/api\/auth\/logout$/, 'Signed out'],
  [/\/runs$/, 'Started a dbt run'],
  [/\/git\/commit$/, 'Committed'],
  [/\/git\/push$/, 'Pushed'],
  [/\/git\/(switch|branch)$/, 'Changed branch'],
  [/\/files\/content$/, 'Edited a file'],
  [/\/connections\//, 'Changed a connection'],
  [/\/trigger$/, 'Triggered a job'],
  [/\/jobs/, 'Changed jobs'],
  [/\/api\/users/, 'Changed users'],
  [/\/api\/me\/tokens/, 'Managed API tokens'],
  [/\/api\/settings$/, 'Changed settings'],
  [/^POST \/api\/projects$/, 'Added a project'],
]

function describe(a: AuditEntry) {
  const key = `${a.method} ${a.path}`
  if (a.detail) return a.detail
  return WHAT.find(([re]) => re.test(key))?.[1] ?? key
}

export default function Audit() {
  const { can } = useSession()
  const [user, setUser] = useState('')
  const { data: users } = useApi<{ username: string; name: string | null }[]>('/api/users')
  const { data, error, reload } = useApi<AuditEntry[]>(can('admin') ? `/api/audit?limit=500${user ? `&username=${encodeURIComponent(user)}` : ''}` : null, [user])
  if (!can('admin')) return <Empty>Only admins can see the audit log.</Empty>
  return (
    <>
      <div className="page-head">
        <div><h1>Audit log</h1><div className="sub">Every change anyone made through Eltmo, newest first.</div></div>
        <ActionBar>
          <Combobox style={{ minWidth: 200 }} ariaLabel="Filter by user" value={user} onChange={setUser} placeholder="Filter by user"
            options={[{ value: '', label: 'Everyone' }, ...(users ?? []).map((u) => ({ value: u.username, label: u.name || u.username, hint: u.username }))]} />
          <button onClick={reload}>Refresh</button>
        </ActionBar>
      </div>
      {!data ? <Pending error={error} /> : data.length ? (
        <div className="table-wrap panel">
          <table>
            <thead><tr><th>When</th><th>Who</th><th>What</th><th>Request</th><th>Result</th></tr></thead>
            <tbody>
              {data.map((a) => (
                <tr key={a.id}>
                  <td>{fmtTime(a.at)}</td>
                  <td>{a.username ?? '–'}</td>
                  <td>{describe(a)}</td>
                  <td className="mono" style={{ fontSize: 12 }}>{a.method} {a.path}</td>
                  <td><span className={`badge ${a.status < 400 ? 'b-ok' : 'b-bad'}`}>{a.status}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <Empty>Nothing recorded yet.</Empty>}
    </>
  )
}
