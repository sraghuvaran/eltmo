// Shared button and page-header pieces. Every button in the app should use
// these classes (or the same classes on a plain <button>): one height, one
// weight, one radius, labels never wrap. See docs/buttons.md.
import { Children, isValidElement, useEffect, useRef, useState } from 'react'
import type { ButtonHTMLAttributes, CSSProperties, ReactElement, ReactNode } from 'react'
import { Link } from 'react-router-dom'
import Icon from './Icon'

export type ButtonVariant = 'primary' | 'secondary' | 'danger' | 'ghost'

type Common = {
  variant?: ButtonVariant
  size?: 'md' | 'sm'
  icon?: string
  children?: ReactNode
}

export function buttonClass(variant: ButtonVariant = 'secondary', size: 'md' | 'sm' = 'md', extra = '') {
  return ['btn', variant === 'secondary' ? '' : variant === 'primary' ? 'primary' : variant === 'danger' ? 'danger' : 'ghost', size === 'sm' ? 'sm' : '', extra].filter(Boolean).join(' ')
}

/** <Button variant="primary" icon="plus">New pipeline</Button>. Use `to` for a router link, `href` for a download or external link. */
export function Button({ variant = 'secondary', size = 'md', icon, children, to, href, download, className, ...rest }:
  Common & { to?: string; href?: string; download?: string } & ButtonHTMLAttributes<HTMLButtonElement>) {
  const cls = buttonClass(variant, size, className)
  const inner = <>{icon && <Icon name={icon} size={14} />}{children}</>
  if (to) return <Link className={cls} to={to}>{inner}</Link>
  if (href) return <a className={cls} href={href} download={download}>{inner}</a>
  return <button type="button" className={cls} {...rest}>{inner}</button>
}

function useNarrow(px = 720) {
  const q = `(max-width: ${px}px)`
  const [n, setN] = useState(() => typeof window !== 'undefined' && window.matchMedia(q).matches)
  useEffect(() => {
    const m = window.matchMedia(q)
    const f = () => setN(m.matches)
    m.addEventListener('change', f)
    f()
    return () => m.removeEventListener('change', f)
  }, [q])
  return n
}

function isPrimary(c: ReactNode) {
  if (!isValidElement(c)) return false
  const p = (c as ReactElement<{ className?: string; variant?: string }>).props
  return p.variant === 'primary' || /(^|\s)primary(\s|$)/.test(p.className ?? '')
}

/**
 * The right-hand actions of a page header. One row, never wraps. On a narrow
 * screen the primary action stays visible and the rest move into a "More" menu.
 */
export function ActionBar({ children }: { children?: ReactNode }) {
  const narrow = useNarrow()
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const h = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', h)
    return () => document.removeEventListener('mousedown', h)
  }, [open])
  const items = Children.toArray(children).filter(Boolean)
  if (!narrow || items.length < 2) return <div className="action-bar">{items}</div>
  const keep = items.filter(isPrimary)
  const rest = items.filter((c) => !isPrimary(c))
  if (!rest.length) return <div className="action-bar">{items}</div>
  return (
    <div className="action-bar" ref={ref}>
      <div className="menu-wrap">
        <button type="button" className="btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}>
          More <Icon name="chevron" size={12} />
        </button>
        {open && <div className="menu" role="menu" onClick={() => setOpen(false)}>{rest}</div>}
      </div>
      {keep}
    </div>
  )
}

/** A button that opens a small menu of choices, e.g. "New environment" > Development / Staging / Production. */
export function MenuButton({ label, icon, variant = 'secondary', items, only }: {
  label: string; icon?: string; only?: boolean // the icon alone; the label is for screen readers
  variant?: ButtonVariant
  items: { label: string; onClick: () => void; disabled?: boolean }[]
}) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const h = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false) }
    // a menu placed on the screen does not move along with the list it came from
    const scrolled = (e: Event) => { if (only && !ref.current?.contains(e.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', h)
    document.addEventListener('scroll', scrolled, true)
    return () => { document.removeEventListener('mousedown', h); document.removeEventListener('scroll', scrolled, true) }
  }, [open, only])
  // In a row of a list that scrolls, the menu would be cut off at the edge of the list: place it on the screen
  // instead, on the side of the button with the most room
  const [place, setPlace] = useState<CSSProperties>()
  const toggle = () => {
    if (only && !open && ref.current) {
      const r = ref.current.getBoundingClientRect(), bar = document.querySelector('.phone-bar')?.getBoundingClientRect()
      const end = bar?.height ? bar.top : window.innerHeight
      const below = end - r.bottom - 8, above = r.top - 8, down = below >= 240 || below >= above
      setPlace({ position: 'fixed', left: 'auto', right: Math.max(8, window.innerWidth - r.right), overflow: 'auto', maxHeight: Math.min(360, down ? below : above),
        ...(down ? { top: r.bottom, bottom: 'auto' } : { bottom: window.innerHeight - r.top, top: 'auto' }) })
    }
    // a button near the left edge, as on a phone: the menu would run off the screen
    if (!only && !open && ref.current) setPlace(ref.current.getBoundingClientRect().right < 260 ? { left: 0, right: 'auto' } : undefined)
    setOpen(!open)
  }
  return (
    <div className="menu-wrap" ref={ref}>
      <button type="button" className={buttonClass(variant)} aria-haspopup="menu" aria-expanded={open} aria-label={only ? label : undefined} onClick={toggle}>
        {icon && <Icon name={icon} size={14} />}{!only && <>{label} <Icon name="chevron" size={12} /></>}
      </button>
      {open && (
        <div className="menu" role="menu" style={place}>
          {items.map((it) => <button key={it.label} type="button" role="menuitem" disabled={it.disabled} onClick={() => { setOpen(false); it.onClick() }}>{it.label}</button>)}
        </div>
      )}
    </div>
  )
}
