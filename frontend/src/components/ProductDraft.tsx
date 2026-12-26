import { useEffect, useRef, useState } from 'react'
import { AiAsk, AiHow, AiNote, useAi, useAsk } from './ai'
import { ErrorBox } from './common'
import Icon from './Icon'

export interface ProductTexts { name: string; title: string; description: string; audience: string; questions: string[]; limits: string; domain: string; models: string[] }
interface Draft { name: string; title: string; description: string; audience?: string; questions?: string[]; limits?: string; domain: string; models: { name: string; why: string }[]; cannot?: string }

const SAID: Record<string, string> = { audience: 'who it is for', limits: 'known limits' }

/** Fills what is still empty in the form of a data product. What somebody wrote or chose stays, with the suggestion next to it. */
export default function ProductDraft({ projectId, editing, now, onChange }: { projectId: string; editing: string | null; now: ProductTexts; onChange: (next: Partial<ProductTexts>) => void }) {
  const ai = useAi(projectId)
  const { ask, busy, done, error, how, step } = useAsk<Draft>()
  const [about, setAbout] = useState('')
  const [filled, setFilled] = useState<string[]>([])
  const latest = useRef(now) // the form may be typed in while the answer is on its way
  useEffect(() => { latest.current = now })
  if (!ai?.features.products) return null
  const draft = async () => {
    setFilled([])
    const { name: _, ...have } = now
    const got = await ask(`/api/projects/${projectId}/ai/product`, { about, editing: editing ?? '', ...have })
    if (!got || got.cannot) return
    const next: Partial<ProductTexts> = {}, mine = latest.current
    if (!mine.name.trim()) next.name = got.name
    if (!mine.title.trim() && got.title) next.title = got.title
    if (!mine.description.trim()) next.description = got.description
    if (!mine.audience.trim() && got.audience) next.audience = got.audience
    if (!mine.questions.length && got.questions?.length) next.questions = got.questions
    if (!mine.limits.trim() && got.limits) next.limits = got.limits
    if (!mine.domain.trim() && got.domain) next.domain = got.domain
    if (!mine.models.length) next.models = got.models.map((m) => m.name)
    setFilled(Object.keys(next))
    onChange(next)
  }
  const good = done && !done.cannot ? done : null
  return (
    <div className="product-draft">
      <AiAsk mayBeEmpty label="What is the data product for?" placeholder="What is it for? Like: who our customers are and what they buy" button="Draft it" busy={busy} value={about} onChange={setAbout} onAsk={() => void draft()} />
      {!done && !busy && !error && <p className="hint">The AI suggests models and writes the texts. Leave the box empty to let it pick a group. Nothing is saved until you press {editing ? 'Save changes' : 'Create data product'}.</p>}
      {busy && <p className="sub" role="status">{step || 'Looking at your models'}…</p>}
      <ErrorBox error={error} />
      {done?.cannot && <p className="sub" role="status">{done.cannot}</p>}
      {good && (
        <>
          <p className="sub" role="status">{filled.length ? `Filled in below: ${filled.map((f) => SAID[f] ?? f).join(', ')}. Read it and change what is not right.` : 'You filled in everything already. Its suggestions are here.'} <AiNote ai={ai} /></p>
          <h3>Models it suggests</h3>
          <ul className="product-picks">{good.models.map((m) => {
            const on = now.models.includes(m.name)
            return (
              <li key={m.name}>
                <button type="button" className="sm" aria-pressed={on} aria-label={`${on ? 'Take out' : 'Add'} ${m.name}`} onClick={() => onChange({ models: on ? now.models.filter((x) => x !== m.name) : [...now.models, m.name] })}><Icon name={on ? 'check' : 'plus'} size={13} />{on ? 'In' : 'Add'}</button>
                <span><b>{m.name}</b>{m.why && <> <span className="sub">{m.why}</span></>}</span>
              </li>
            )
          })}</ul>
          {good.description !== now.description && !filled.includes('description') && (
            <div className="product-text"><h3>Description it suggests</h3><p>{good.description}</p><button type="button" className="sm" onClick={() => onChange({ description: good.description })}>Use this description</button></div>
          )}
        </>
      )}
      <AiHow how={how} />
    </div>
  )
}
