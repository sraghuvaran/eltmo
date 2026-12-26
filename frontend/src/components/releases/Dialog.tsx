import type { ReactNode } from 'react'
import Icon from '../Icon'

export default function Dialog({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-label={title} onClick={onClose} onKeyDown={(e) => { if (e.key === 'Escape') onClose() }}>
      <div className="xp-dialog rel-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="spread"><h2>{title}</h2><button type="button" autoFocus className="ghost" aria-label="Close" onClick={onClose}><Icon name="x" size={16} /></button></div>
        {children}
      </div>
    </div>
  )
}
