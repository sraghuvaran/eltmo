import { useEffect, useRef, useState } from 'react'
import Icon from './Icon'

type Branches = { local: string[]; remote_only: string[]; protected?: Record<string, string> }

/** The branch list in the top bar: a themed list (not a native select), with delete for local branches. */
export default function BranchPicker({ current, branches, disabled, onSwitch, onDelete }: {
  current: string
  branches: Branches | null | undefined
  disabled?: boolean
  onSwitch: (name: string) => void
  onDelete: (name: string) => Promise<void>
}) {
  const [open, setOpen] = useState(false)
  const [confirm, setConfirm] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const away = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) { setOpen(false); setConfirm(null) } }
    const esc = (e: KeyboardEvent) => { if (e.key === 'Escape') { setOpen(false); setConfirm(null) } }
    document.addEventListener('mousedown', away)
    document.addEventListener('keydown', esc)
    return () => { document.removeEventListener('mousedown', away); document.removeEventListener('keydown', esc) }
  }, [open])
  const local = branches?.local ?? []
  const prot = branches?.protected ?? {}
  const pick = (b: string) => { setOpen(false); setConfirm(null); if (b !== current) onSwitch(b) }
  const remove = async (b: string) => {
    setBusy(true); setError('')
    try { await onDelete(b); setConfirm(null) } catch (e) { setError(e instanceof Error ? e.message : String(e)) } finally { setBusy(false) }
  }
  return (
    <div className="bp" ref={ref}>
      <button type="button" className="bp-btn" aria-label="Branch" aria-haspopup="listbox" aria-expanded={open} disabled={disabled}
        onClick={() => { setOpen((o) => !o); setError(''); setConfirm(null) }}>
        <Icon name="branch" size={14} /> <span className="bp-name mono">{current}</span> <span className="bp-caret">▾</span>
      </button>
      {open && (
        <div className="bp-menu" role="listbox">
          <div className="bp-head">Local branches</div>
          {(local.includes(current) ? local : [current, ...local]).map((b) => (
            <div key={b} className={'bp-row' + (b === current ? ' on' : '')} role="option" aria-selected={b === current}>
              {confirm === b ? (
                <>
                  <span className="bp-ask">Delete {b}?</span>
                  <button type="button" className="bp-del" disabled={busy} onClick={() => remove(b)}>Delete</button>
                  <button type="button" className="bp-x" onClick={() => setConfirm(null)}>Cancel</button>
                </>
              ) : (
                <>
                  <button type="button" className="bp-item mono" onClick={() => pick(b)}>{b === current ? '✓ ' : ''}{b}</button>
                  {prot[b] ? <span className="bp-lock" title={`Protected: ${prot[b]}`}>protected</span>
                    : b !== current && <button type="button" className="bp-x" title={`Delete local branch ${b}`} aria-label={`Delete local branch ${b}`} onClick={() => { setConfirm(b); setError('') }}>✕</button>}
                </>
              )}
            </div>
          ))}
          {!!branches?.remote_only.length && <div className="bp-head">On origin</div>}
          {branches?.remote_only.map((b) => (
            <div key={b} className="bp-row"><button type="button" className="bp-item mono" onClick={() => pick(b)}>{b}</button></div>
          ))}
          {error && <div className="bp-err" role="alert">{error}</div>}
        </div>
      )}
    </div>
  )
}
