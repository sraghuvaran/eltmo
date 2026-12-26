import { Link } from 'react-router-dom'
import type { Failure } from '../api'
import { ExplainFailure } from './ai'

const WHAT: Record<string, string> = {
  nodes: 'What failed',
  startup: 'dbt could not start the run',
  unknown: 'The run failed',
}

/** The error summary on a failed run or job step: what broke, the likely cause, and where to go next. */
export function FailureBox({ failure, projectId, runId, actions }: { failure: Failure; projectId: string; runId?: number; actions?: React.ReactNode }) {
  return (
    <div className="failure-box" role="alert">
      <div className="failure-head">
        <div>
          <div className="failure-title">{WHAT[failure.scope] ?? 'What failed'}</div>
          <div className="failure-headline">{failure.headline}</div>
        </div>
        {actions && <div className="row">{actions}</div>}
      </div>
      {failure.hint && <div className="failure-hint"><strong>Likely cause.</strong> {failure.hint}</div>}
      {failure.failed.length > 0 && (
        <ul className="failure-nodes">
          {failure.failed.slice(0, 8).map((n) => (
            <li key={n.unique_id}>
              <Link to={`/p/${projectId}/catalog/${encodeURIComponent(n.unique_id)}`} className="mono">{n.name}</Link>
              <span className="hint"> {n.resource_type}{n.failures ? ` · ${n.failures} failing rows` : ''}</span>
              {n.message && <div className="failure-msg">{n.message.split('\n')[0]}</div>}
            </li>
          ))}
          {failure.failed.length > 8 && <li className="hint">and {failure.failed.length - 8} more in the table below</li>}
        </ul>
      )}
      {failure.log_error && <pre className="failure-log">{failure.log_error}</pre>}
      {runId !== undefined && <ExplainFailure runId={runId} projectId={projectId} />}
    </div>
  )
}
