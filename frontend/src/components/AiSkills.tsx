import { useState } from 'react'
import { api } from '../api'
import { ErrorBox, useApi } from './common'
import Icon from './Icon'

interface Found {
  instructions: string | null; instructions_cut: boolean
  skills: { name: string; description: string; problem: string | null; path: string }[]
  starters: { name: string; description: string }[]
}
const AGENTS = `# How we work

The AI in Eltmo follows this file for every question. Write short rules, for example:

- Staging models only rename and cast. Business logic starts in intermediate models.
- Names of dates end in \`_date\`, of timestamps in \`_at\`.
- Every model has a description that says what one row is.
`
const skillText = (name: string, when: string) => `---
name: ${name}
description: ${JSON.stringify(when)}
---

# ${name.replace(/-/g, ' ')}

Write here how your team does this, step by step. An example of a good result helps most.
`

/** What the team wrote down for the AI: files of the project, so a change goes through Git like any other. */
export default function AiSkills({ base, filesKey, onOpen, onFiles }: { base: string; filesKey: number; onOpen: (path: string) => void; onFiles: () => void }) {
  const [open, setOpen] = useState(false)
  const { data, reload } = useApi<Found>(`${base}/ide/skills`, [filesKey])
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const [when, setWhen] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (!data) return null
  const slug = name.trim().toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)
  const taken = data.skills.some((s) => s.name === slug)
  const make = async (fn: () => Promise<string>) => {
    setBusy(true); setError(null)
    try {
      const path = await fn()
      setAdding(false); setName(''); setWhen('')
      onFiles(); void reload(); onOpen(path)
    } catch (e) { setError((e as Error).message) } finally { setBusy(false) }
  }
  const write = (path: string, content: string) => make(async () => { await api.put(`${base}/files/content`, { path, content }); return path })
  const good = data.skills.filter((s) => !s.problem).length
  const has = [data.instructions && 'instructions', good && `${good} skill${good === 1 ? '' : 's'}`].filter(Boolean).join(', ')
  return (
    <div className="ai-how">
      <button type="button" className="ai-how-top" aria-expanded={open} onClick={() => setOpen(!open)}><Icon name="chevron" size={13} />Instructions and skills <span className="hint">{has || 'none yet'}</span></button>
      {open && (
        <div className="ai-how-in ai-skills">
          <p className="hint">Teach the AI how your team works. These are files in your project, so you commit them and review them in a pull request. They are sent to the AI provider. They guide the AI, but cannot give it your data or let it save or run anything.</p>
          <ErrorBox error={error} />
          <h4>Instructions</h4>
          <div className="ai-skill">
            <span><b className="mono">AGENTS.md</b><span className="hint">{data.instructions_cut ? 'Too long: only the first 20,000 characters are used' : 'Rules the AI follows for every question'}</span></span>
            {data.instructions ? <button type="button" onClick={() => onOpen(data.instructions!)}>Open</button> : <button type="button" disabled={busy} onClick={() => void write('AGENTS.md', AGENTS)}>Write them</button>}
          </div>
          <h4>Skills</h4>
          <p className="hint">How to do one kind of work. The AI picks a skill when its description fits what you ask.</p>
          {data.skills.map((s) => (
            <div key={s.name} className="ai-skill">
              <span><b className="mono">{s.name}</b><span className="hint">{s.description}</span>{s.problem && <span className="ai-problem">Not used: {s.problem}.</span>}</span>
              <button type="button" onClick={() => onOpen(s.path)}>Open</button>
            </div>
          ))}
          {adding ? (
            <div className="ai-new">
              <div className="field"><label htmlFor="ai-skill-name">Name</label><input id="ai-skill-name" value={name} maxLength={80} placeholder="Build a staging model" onChange={(e) => setName(e.target.value)} />
                <div className="hint">{taken ? 'There is a skill with this name already.' : slug ? <>Saved as <span className="mono">.agents/skills/{slug}/SKILL.md</span></> : 'A few words'}</div></div>
              <div className="field"><label htmlFor="ai-skill-when">When should the AI use it?</label><input id="ai-skill-when" value={when} maxLength={1000} placeholder="Use when creating or changing a staging model" onChange={(e) => setWhen(e.target.value)} /></div>
              <div className="row">
                <button type="button" className="primary" disabled={busy || !slug || taken || !when.trim()} onClick={() => void write(`.agents/skills/${slug}/SKILL.md`, skillText(slug, when.trim()))}>Create and open</button>
                <button type="button" onClick={() => setAdding(false)}>Cancel</button>
              </div>
            </div>
          ) : <div className="row"><button type="button" onClick={() => setAdding(true)}><Icon name="plus" size={14} />New skill</button></div>}
          {data.starters.length > 0 && (
            <>
              <h4>Ready to add</h4>
              <p className="hint">Open-source skills by dbt Labs (Apache-2.0). Adding one copies its files into your project, where you can change them.</p>
              {data.starters.map((s) => (
                <div key={s.name} className="ai-skill"><span><b className="mono">{s.name}</b><span className="hint">{s.description}</span></span>
                  <button type="button" disabled={busy} onClick={() => void make(async () => (await api.post<{ path: string }>(`${base}/ide/skills`, { name: s.name })).path)}>Add</button></div>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  )
}
