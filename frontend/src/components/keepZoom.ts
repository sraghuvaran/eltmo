/**
 * iPhones and iPads zoom the page in when a field with text under 16px gets the focus, and leave it zoomed.
 * Holding the scale at 1 only while a field is in use stops that, and people can still pinch to zoom otherwise.
 */
export function keepZoom() {
  const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1)
  const meta = document.querySelector<HTMLMetaElement>('meta[name="viewport"]')
  if (!apple || !meta) return
  const usual = meta.content
  const isField = (t: EventTarget | null) => t instanceof Element && !!t.closest('input, select, textarea, label')
  const hold = (e: Event) => { if (isField(e.target)) meta.content = `${usual}, maximum-scale=1` }
  document.addEventListener('touchstart', hold, { capture: true, passive: true })
  document.addEventListener('focusin', hold, true)
  document.addEventListener('focusout', () => { meta.content = usual }, true)
  // a touch that did not end in a field, such as the start of a scroll
  document.addEventListener('touchend', () => window.setTimeout(() => { if (!isField(document.activeElement)) meta.content = usual }, 500), { capture: true, passive: true })
}
