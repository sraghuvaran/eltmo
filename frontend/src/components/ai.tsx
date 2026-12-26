import { useCallback, useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, getEnv, ownWorkPage, stream } from '../api'
import { useSession } from './auth'
import { ErrorBox } from './common'
import Icon from './Icon'
import Markdown from './Markdown'

export type AiFeature = 'failures' | 'develop' | 'docs' | 'explore' | 'sql' | 'products'
export interface AiStatus { enabled: boolean; features: Record<AiFeature, boolean>; provider?: string; model?: string }

// Several boxes on one page ask the same thing, so the answer is shared for a short while
const kept = new Map<string, { at: number; status: Promise<AiStatus> }>()
export const forgetAi = () => kept.clear()

/** What this person can use here. Nothing about AI shows until the answer is in, and nothing at all when it is off. */
export function useAi(projectId: string | undefined): AiStatus | null {
  const [status, setStatus] = useState<AiStatus | null>(null)
  const [round, setRound] = useState(0)
  useEffect(() => {
    const again = () => setRound((n) => n + 1)
    window.addEventListener('eltmo:env', again)
    return () => window.removeEventListener('eltmo:env', again)
  }, [])
  useEffect(() => {
    if (!projectId) return
    let alive = true
    const key = `${projectId}|${ownWorkPage(projectId, location.pathname) ? '' : getEnv(projectId)}`
    let entry = kept.get(key)
    if (!entry || Date.now() - entry.at > 30_000) {
      entry = { at: Date.now(), status: api.get<AiStatus>(`/api/projects/${projectId}/ai`) }
      kept.set(key, entry)
    }
    entry.status.then((s) => { if (alive) setStatus(s.enabled ? s : null) }).catch(() => { kept.delete(key); if (alive) setStatus(null) })
    return () => { alive = false }
  }, [projectId, round])
  return status
}

/** Something that was sent along with a question. */
export interface AiLooked { kind: 'run' | 'file' | 'model' | 'names' | 'instructions' | 'skill'; name: string }
type Wire<D> = { type: 'text'; text: string } | { type: 'thinking'; text: string } | { type: 'step'; text: string } | { type: 'looked'; items: AiLooked[] } | { type: 'wait'; writing?: boolean } | { type: 'error'; message: string } | ({ type: 'done' } & D)

/** One question at a time. `text` grows while the answer comes in; `done` is the checked result at the end. `how` is for AiHow. */
export function useAsk<D extends object>() {
  const [busy, setBusy] = useState(false)
  const [text, setText] = useState('')
  const [writing, setWriting] = useState(false)
  const [looked, setLooked] = useState<AiLooked[]>([])
  const [thinking, setThinking] = useState('')
  const [step, setStep] = useState('')
  const [done, setDone] = useState<D | null>(null)
  const [error, setError] = useState<string | null>(null)
  const running = useRef<AbortController | null>(null)
  useEffect(() => () => running.current?.abort(), [])
  const reset = useCallback(() => { running.current?.abort(); running.current = null; setBusy(false); setText(''); setDone(null); setError(null); setWriting(false); setLooked([]); setThinking(''); setStep('') }, [])
  const ask = useCallback(async (url: string, body: unknown): Promise<D | null> => {
    reset()
    const mine = new AbortController()
    running.current = mine
    setBusy(true)
    let got: D | null = null
    try {
      await stream<Wire<D>>(url, body, (e) => {
        if (running.current !== mine) return
        if (e.type === 'text') setText((t) => t + e.text)
        else if (e.type === 'thinking') setThinking((t) => t + e.text)
        else if (e.type === 'step') setStep(e.text)
        else if (e.type === 'looked') setLooked(e.items)
        else if (e.type === 'wait') setWriting(!!e.writing)
        else if (e.type === 'error') setError(e.message)
        else if (e.type === 'done') { got = e; setDone(e) }
      }, mine.signal)
    } catch (e) {
      if (running.current === mine) setError((e as Error).name === 'ApiError' ? (e as Error).message : 'The connection broke off before the answer was complete. Try again.')
    }
    if (running.current !== mine) return null
    running.current = null
    setBusy(false)
    return got
  }, [reset])
  return { ask, reset, busy, text, writing, done, error, step, how: { looked, thinking, busy, answering: !!text || writing || !!done } }
}

const LOOKED: [AiLooked['kind'], string][] = [['run', 'The failed run'], ['file', 'Files'], ['model', 'Models in detail'], ['names', 'Also'], ['instructions', 'Instructions of your team'], ['skill', 'Skills']]

/** How the answer came about: what the AI was given, and what it says about its thinking, as it comes in. */
export function AiHow({ how }: { how: ReturnType<typeof useAsk>['how'] }) {
  const { looked, thinking, busy, answering } = how
  const [open, setOpen] = useState<boolean | null>(null) // null: open while it thinks, closed once it answers
  const box = useRef<HTMLDivElement>(null)
  const shown = open ?? (busy && !answering && !!thinking)
  useEffect(() => { if (!busy && !looked.length) setOpen(null) }, [busy, looked.length])
  useEffect(() => { if (busy && box.current) box.current.scrollTop = box.current.scrollHeight }, [thinking, busy, shown])
  if (!looked.length) return null
  return (
    <div className="ai-how">
      <button type="button" className="ai-how-top" aria-expanded={shown} onClick={() => setOpen(!shown)}><Icon name="chevron" size={13} />{busy && !answering && thinking ? 'What it is thinking' : 'How it got to this answer'}</button>
      {shown && (
        <div className="ai-how-in">
          <h4>What it looked at</h4>
          <dl>{LOOKED.filter(([kind]) => looked.some((i) => i.kind === kind)).map(([kind, label]) => (
            <div key={kind}><dt>{label}</dt><dd>{looked.filter((i) => i.kind === kind).map((i) => <span key={i.name} className={kind === 'run' || kind === 'names' ? undefined : 'mono'}>{i.name}</span>)}</dd></div>
          ))}</dl>
          <p className="hint">No rows of data were sent.</p>
          <h4>Its thinking</h4>
          {thinking.trim() ? <div className="ai-thinking" ref={box} tabIndex={0} role="log" aria-label="Its thinking"><AiText text={thinking.trim()} /></div>
            : <p className="hint">{busy ? 'Nothing yet.' : 'The model shared nothing about its thinking this time. Not every model does.'}</p>}
        </div>
      )}
    </div>
  )
}

/** An answer in words. It shows no images and no links: see Markdown's `plain`. */
export const AiText = ({ text }: { text: string }) => <Markdown text={text} plain className="ai-text" />

// A ring that waves in and out six times. Two of them, one turned by half a wave, make a braid.
const wave = (turn: number) => `M${Array.from({ length: 120 }, (_, i) => {
  const at = (i / 120) * 2 * Math.PI, r = 15.5 + 5.5 * Math.cos(6 * at + turn)
  return `${(r * Math.cos(at)).toFixed(2)} ${(r * Math.sin(at)).toFixed(2)}`
}).join('L')}Z`
const BRAID = [wave(0), wave(Math.PI)]

/** Ripples while the AI works. Shown only then; what stands in its place the rest of the time is the still sparkle. */
export const AiRipple = () => (
  <svg className="ai-ripple" width={20} height={20} viewBox="-24 -24 48 48" aria-hidden="true">{BRAID.map((d) => <path key={d} d={d} />)}</svg>
)

export const AiWait = ({ children, onStop }: { children: string; onStop: () => void }) => (
  <div className="ai-wait" role="status"><AiRipple />{children}<button type="button" className="link" onClick={onStop}>Stop</button></div>
)

export const AiNote = ({ ai }: { ai: AiStatus }) => <span className="hint">{ai.model} from {ai.provider}. Check what it says.</span>

/** A line to type a question in, with the button next to it. */
export function AiAsk({ label, placeholder, button, busy, value, onChange, onAsk, mayBeEmpty }: {
  label: string; placeholder: string; button: string; busy: boolean; value: string; onChange: (v: string) => void; onAsk: () => void; mayBeEmpty?: boolean
}) {
  const ready = (mayBeEmpty || !!value.trim()) && !busy
  return (
    <div className="ai-ask">
      {busy ? <AiRipple /> : <Icon name="sparkle" size={16} />}
      <input aria-label={label} placeholder={placeholder} maxLength={4000} value={value} onChange={(e) => onChange(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); if (ready) onAsk() } }} />
      <button type="button" disabled={!ready} onClick={onAsk}>{busy ? 'Thinking…' : button}</button>
    </div>
  )
}

// ---- from a failed run to the file in Develop ----------------------------------------------------------

export interface AiFix { path: string; question: string }
const fixKey = (projectId: string) => `eltmo.ai.fix.${projectId}`
export function takeFix(projectId: string): AiFix | null {
  const text = sessionStorage.getItem(fixKey(projectId))
  sessionStorage.removeItem(fixKey(projectId))
  try { return text ? JSON.parse(text) as AiFix : null } catch { return null }
}

/** "Explain with AI" on a failed run, and from there to the file that has to change. */
export function ExplainFailure({ runId, projectId }: { runId: number; projectId: string }) {
  const ai = useAi(projectId)
  const { can } = useSession()
  const navigate = useNavigate()
  const { ask, reset, busy, text, done, error, how, step } = useAsk<{ files: { path: string; error: string }[] }>()
  useEffect(() => reset, [runId, reset])
  if (!ai?.features.failures) return null
  const fix = (f: { path: string; error: string }) => {
    sessionStorage.setItem(fixKey(projectId), JSON.stringify({ path: f.path, question: `Fix this error in this file.\n\n${f.error}\n\nWhat was found out about it:\n${text.slice(0, 3000)}` }))
    if (location.pathname === `/p/${projectId}/develop`) window.dispatchEvent(new Event('eltmo:ai-fix'))
    else navigate(`/p/${projectId}/develop`)
  }
  return (
    <div className="ai-explain">
      {!text && !busy && <button type="button" onClick={() => void ask(`/api/runs/${runId}/ai/explain`, {})}><Icon name="sparkle" size={14} />Explain with AI</button>}
      {busy && <AiWait onStop={reset}>{text ? 'Writing' : step || (how.thinking ? 'Thinking' : 'Reading the error and the code')}</AiWait>}
      <AiHow how={how} />
      {text && <AiText text={text} />}
      <ErrorBox error={error} />
      {done && (
        <div className="row" style={{ marginTop: 10 }}>
          {ai.features.develop && can('developer') && done.files.map((f) => <button key={f.path} type="button" onClick={() => fix(f)}><Icon name="code" size={14} />Fix {f.path.split('/').pop()} in Develop</button>)}
          <AiNote ai={ai} />
        </div>
      )}
    </div>
  )
}
