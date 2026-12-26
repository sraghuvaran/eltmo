// In-app confirmation dialog. window.confirm() is silently suppressed in
// embedded browsers (e.g. the Claude app pane), which made buttons like
// "Discard" do nothing. This renders a real dialog instead.
import { createRoot } from 'react-dom/client'

export function askConfirm(message: string, okLabel = 'Confirm'): Promise<boolean> {
  return new Promise((resolve) => {
    const host = document.createElement('div')
    document.body.appendChild(host)
    const root = createRoot(host)
    const done = (v: boolean) => {
      root.unmount()
      host.remove()
      resolve(v)
    }
    root.render(
      <div className="overlay" role="dialog" aria-modal="true" onClick={() => done(false)}
        onKeyDown={(e) => { if (e.key === 'Escape') done(false) }}>
        <div className="palette" style={{ width: 440, padding: 20 }} onClick={(e) => e.stopPropagation()}>
          <p style={{ margin: '0 0 16px', whiteSpace: 'pre-wrap' }}>{message}</p>
          <div className="row" style={{ justifyContent: 'flex-end', gap: 8 }}>
            <button autoFocus onClick={() => done(false)}>Cancel</button>
            <button className="danger" onClick={() => done(true)}>{okLabel}</button>
          </div>
        </div>
      </div>,
    )
  })
}

/** Run `fn` only if the person confirms. */
export function ifConfirmed(message: string, fn: () => unknown, okLabel?: string): void {
  void askConfirm(message, okLabel).then((ok) => { if (ok) fn() })
}
