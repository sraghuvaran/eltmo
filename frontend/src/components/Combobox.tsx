import { useEffect, useId, useMemo, useRef, useState } from 'react'

export interface ComboOption { value: string; label: string; hint?: string }

interface Base {
  options: ComboOption[]
  placeholder?: string
  ariaLabel?: string
  disabled?: boolean
  emptyText?: string
  className?: string
  style?: React.CSSProperties
}
type Props = Base & (
  | { multiple?: false; value: string; onChange: (v: string) => void; freeText?: false }
  // create: something typed that is not in the list can be added too
  | { multiple: true; value: string[]; onChange: (v: string[]) => void; freeText?: false; create?: boolean }
  // freeText: the value is a string the user types (like a dbt selector); options only suggest
  // completions for the word being typed.
  | { multiple?: false; freeText: true; value: string; onChange: (v: string) => void; whole?: boolean }
)
// whole (with freeText): pick a known value or type a new one; the list filters on the whole text, not the last word.

const norm = (s: string) => s.toLowerCase()

/** Searchable dropdown: type to filter, arrows + Enter to pick, Escape to close.
 *  Single, multi, or free-text-with-suggestions. One component for the whole app. */
export default function Combobox(props: Props) {
  const { options, placeholder, ariaLabel, disabled, emptyText = 'No matches', className, style } = props
  const id = useId()
  const root = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const [typed, setTyped] = useState(false) // since the list opened

  const multi = props.multiple === true
  const create = multi && (props as { create?: boolean }).create === true
  const free = props.freeText === true
  const whole = free && (props as { whole?: boolean }).whole === true
  const selected: string[] = multi ? (props.value as string[]) : props.value ? [props.value as string] : []

  // in free-text mode we search on the last word only, minus selector prefixes like + and @
  // a value that was already there is not a search: the list starts with everything, until something is typed
  const word = whole ? (typed ? props.value as string : '') : free ? ((props.value as string).split(/\s+/).pop() ?? '').replace(/^[+@]*/, '').replace(/\+*$/, '') : query
  const shown = useMemo(() => {
    const q = norm(word.trim())
    const list = q ? options.filter((o) => norm(o.label).includes(q) || norm(o.value).includes(q) || norm(o.hint ?? '').includes(q)) : options
    const added = word.trim()
    if (create && added && !options.some((o) => o.value === added)) return [...list.slice(0, 199), { value: added, label: `Add "${added}"` }]
    // a new value can be the start of a known one ("growth" next to "growth-marketing"): offer it as it was typed
    if (whole && added && list.length && !options.some((o) => o.value === added || o.label === added)) return [...list.slice(0, 199), { value: added, label: `Use "${added}"` }]
    return list.slice(0, 200)
  }, [options, word, create, whole])

  useEffect(() => setActive(whole && !typed ? Math.max(0, options.findIndex((o) => o.value === props.value)) : 0), [word, open]) // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (!open) setTyped(false) }, [open])
  useEffect(() => {
    if (!open) return
    const off = (e: MouseEvent) => { if (!root.current?.contains(e.target as Node)) { setOpen(false); setQuery('') } }
    document.addEventListener('mousedown', off)
    return () => document.removeEventListener('mousedown', off)
  }, [open])
  useEffect(() => {
    if (open) document.getElementById(`${id}-${active}`)?.scrollIntoView({ block: 'nearest' })
  }, [active, open, id])

  const choose = (o: ComboOption) => {
    if (whole) {
      ;(props.onChange as (v: string) => void)(o.value)
      setOpen(false)
    } else if (free) {
      const words = (props.value as string).split(/\s+/)
      const last = words.pop() ?? ''
      const pre = /^[+@]*/.exec(last)?.[0] ?? ''
      const post = /\+*$/.exec(last.slice(pre.length))?.[0] ?? ''
      ;(props.onChange as (v: string) => void)([...words, pre + o.value + post].join(' '))
      setOpen(false)
    } else if (multi) {
      const cur = props.value as string[]
      ;(props.onChange as (v: string[]) => void)(cur.includes(o.value) ? cur.filter((x) => x !== o.value) : [...cur, o.value])
      setQuery('')
      inputRef.current?.focus()
    } else {
      ;(props.onChange as (v: string) => void)(o.value)
      setOpen(false)
      setQuery('')
    }
  }

  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setOpen(true); setActive((a) => Math.min(a + 1, shown.length - 1)) }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)) }
    else if (e.key === 'Enter' && open && whole && !word.trim() && active === 0) { e.preventDefault(); setOpen(false) } // left empty on purpose
    else if (e.key === 'Enter' && open && shown[active]) { e.preventDefault(); choose(shown[active]) }
    else if (e.key === 'Escape') { setOpen(false); setQuery('') }
    else if (e.key === 'Backspace' && multi && !query && selected.length) (props.onChange as (v: string[]) => void)(selected.slice(0, -1))
    else if (e.key === 'Tab') { setOpen(false); setQuery('') }
  }

  const labelOf = (v: string) => options.find((o) => o.value === v)?.label ?? v
  const inputValue = free ? (props.value as string) : open || multi ? query : selected[0] ? labelOf(selected[0]) : ''

  return (
    // A combobox is often wrapped in a <label>: without this, a click inside it is forwarded to the label's first
    // control, which in multi mode is a chip's remove button, so picking an option would remove it again.
    <div ref={root} className={'combo ' + (className ?? '')} style={style} onClick={(e) => e.preventDefault()}>
      <div className={'combo-box' + (multi ? ' multi' : '')} onClick={() => { if (!disabled) { setOpen(true); inputRef.current?.focus() } }}>
        {multi && selected.map((v) => (
          <span key={v} className="combo-chip">
            {labelOf(v)}
            <button type="button" aria-label={`Remove ${labelOf(v)}`} onClick={(e) => { e.stopPropagation(); (props.onChange as (v: string[]) => void)(selected.filter((x) => x !== v)) }}>×</button>
          </span>
        ))}
        <input
          ref={inputRef}
          role="combobox"
          aria-expanded={open}
          aria-controls={`${id}-list`}
          aria-autocomplete="list"
          aria-label={ariaLabel}
          aria-activedescendant={open && shown[active] ? `${id}-${active}` : undefined}
          disabled={disabled}
          className={free && !whole ? 'mono' : undefined}
          placeholder={multi && selected.length ? '' : placeholder}
          value={inputValue}
          onFocus={() => setOpen(true)}
          onChange={(e) => { setOpen(true); setTyped(true); if (free) (props.onChange as (v: string) => void)(e.target.value); else setQuery(e.target.value) }}
          onKeyDown={onKey}
          onClick={(e) => { if (!free && !multi) (e.target as HTMLInputElement).select() }}
        />
        {(!free || whole) && <span className="combo-caret" aria-hidden>▾</span>}
      </div>
      {open && !(free && options.length === 0) && (
        <div id={`${id}-list`} role="listbox" aria-multiselectable={multi || undefined} className="combo-list">
          {shown.length === 0 && <div className="combo-empty">{emptyText}</div>}
          {shown.map((o, i) => {
            const on = selected.includes(o.value)
            return (
              <div key={o.value} id={`${id}-${i}`} role="option" aria-selected={on} className={'combo-opt' + (i === active ? ' active' : '') + (on ? ' on' : '')}
                onMouseEnter={() => setActive(i)} onMouseDown={(e) => { e.preventDefault(); choose(o) }}>
                {multi && <input type="checkbox" readOnly checked={on} tabIndex={-1} style={{ width: 'auto' }} />}
                <span className="combo-label">{o.label}</span>
                {o.hint && <span className="hint combo-hint">{o.hint}</span>}
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
