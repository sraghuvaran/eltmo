import { useEffect, useState } from 'react'
import { AiHow, AiNote, AiText, AiWait, useAsk, type AiFix, type AiStatus } from './ai'
import { TextDiff } from './diff'
import { ErrorBox } from './common'
import Icon from './Icon'
import AiSkills from './AiSkills'

interface Answer { text: string; content: string | null; problem: string | null }
const HINTS: [RegExp, [string, string][]][] = [
  [/\.sql$/, [['Explain', 'Explain what this model does, step by step, for someone who is new to it.'], ['Check for mistakes', 'Look for mistakes: joins that multiply rows, missing filters, columns that may be empty, wrong data types. Do not change the file, only tell me.'], ['Tidy up', 'Make this easier to read without changing its result.']]],
  [/\.ya?ml$/, [['Add descriptions', 'Write the descriptions that are missing. Keep the ones that are there.'], ['Suggest tests', 'Add the dbt tests that make sense for these models and their keys. Keep the ones that are there.'], ['Explain', 'Explain what this file sets up.']]],
  [/\.py$/, [['Explain', 'Explain what this file does, step by step.'], ['Check for mistakes', 'Look for mistakes and for errors that are not handled. Do not change the file, only tell me.']]],
]

/** Ask for a change to the open file, or an explanation of it. A change is shown first and only goes into the editor when it is accepted. */
export default function AiPanel({ base, ai, path, content, fix, onFixTaken, onApply, onOpen, onFiles, filesKey }: {
  base: string; ai: AiStatus; path: string; content: string; fix: AiFix | null; onFixTaken: () => void; onApply: (path: string, content: string) => void
  onOpen: (path: string) => void; onFiles: () => void; filesKey: number
}) {
  const [question, setQuestion] = useState('')
  const [about, setAbout] = useState<{ path: string; content: string } | null>(null) // the file as it was sent
  const [before, setBefore] = useState<{ path: string; content: string; applied: string } | null>(null)
  const { ask, reset, busy, text, writing, done, error, how, step } = useAsk<Answer>()
  const send = (q: string) => { setAbout({ path, content }); setBefore(null); void ask(`${base}/ai/edit`, { path, content, question: q }) }
  useEffect(() => {
    if (!fix || fix.path !== path || busy) return
    setQuestion(fix.question)
    onFixTaken()
  }, [fix, path, busy, onFixTaken])
  const here = about?.path === path
  const change = here && done?.content != null && done.content !== about.content ? done.content : null
  const moved = change !== null && content !== about!.content
  const accept = () => { setBefore({ path, content, applied: change! }); onApply(path, change!); reset(); setQuestion('') }
  const hints = HINTS.find(([kind]) => kind.test(path))?.[1] ?? []
  return (
    <div className="ai-panel">
      <textarea aria-label="What should the AI do with this file?" rows={Math.min(6, Math.max(2, question.split('\n').length))} maxLength={7000} value={question}
        placeholder="Ask for a change, or ask a question about this file. For example: add a column with the days between order and delivery"
        onChange={(e) => setQuestion(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && question.trim() && !busy) send(question) }} />
      <div className="row">
        <button type="button" className="primary" disabled={busy || !question.trim() || !path} onClick={() => send(question)}><Icon name="sparkle" size={14} />Ask</button>
        {hints.map(([label, q]) => <button key={label} type="button" className="ghost" disabled={busy} onClick={() => { setQuestion(''); send(q) }}>{label}</button>)}
        <AiNote ai={ai} />
      </div>
      {about && !here && (busy || done) && <div className="notice">The answer about <span className="mono">{about.path}</span> is shown when that file is open.</div>}
      {here && (
        <>
          {busy && <AiWait onStop={reset}>{writing ? 'Writing the file' : text ? 'Writing' : step || (how.thinking ? 'Thinking' : 'Reading the file')}</AiWait>}
          <AiHow how={how} />
          {(done?.text || text) && <AiText text={done?.text || text} />}
          <ErrorBox error={error} />
          {done && done.content !== null && change === null && <p className="sub">It suggests no change to the file.</p>}
          {change !== null && (
            <>
              <div className="row ai-decide">
                <button type="button" className="primary" disabled={moved} onClick={accept}>Accept the change</button>
                <button type="button" onClick={reset}>Discard</button>
                <span className="hint">{moved ? 'You changed the file since you asked. Ask again to get a change that fits.' : 'Goes into the editor, not saved yet.'}</span>
              </div>
              <ErrorBox error={done?.problem ?? null} />
              <TextDiff before={about!.content} after={change} />
            </>
          )}
        </>
      )}
      {before?.path === path && content === before.applied && (
        <div className="notice">The change is in the editor, not saved yet. <button type="button" className="link" onClick={() => { onApply(path, before.content); setBefore(null) }}>Undo</button></div>
      )}
      <AiSkills base={base} filesKey={filesKey} onOpen={onOpen} onFiles={onFiles} />
    </div>
  )
}
