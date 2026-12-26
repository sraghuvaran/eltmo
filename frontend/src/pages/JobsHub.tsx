import { useSearchParams } from 'react-router-dom'
import Jobs from './Jobs'
import Runs from './Runs'

/** Jobs and their run history on one page, like dbt Cloud: the tab is kept in the address (?tab=history). */
export default function JobsHub() {
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') === 'history' ? 'history' : 'jobs'
  const pick = (t: string) => setParams(t === 'jobs' ? {} : { tab: t }, { replace: true })
  return (
    <>
      <div className="tabs" role="tablist" style={{ marginBottom: 12 }}>
        <button role="tab" aria-selected={tab === 'jobs'} className={tab === 'jobs' ? 'on' : ''} onClick={() => pick('jobs')}>Jobs</button>
        <button role="tab" aria-selected={tab === 'history'} className={tab === 'history' ? 'on' : ''} onClick={() => pick('history')}>Run history</button>
      </div>
      {tab === 'jobs' ? <Jobs /> : <Runs />}
    </>
  )
}
