import { lazy, type ComponentType } from 'react'

type Loaded = { default: ComponentType }

const RELOADED = 'eltmo.reloaded'
const waiting: (() => Promise<unknown>)[] = []

/** Part of the address after the project (`/p/3/catalog/x` gives `catalog/x`), or without the first slash. */
const here = location.pathname.replace(/^\/(p\/\d+\/)?/, '')

/**
 * A page with a download of its own. The page at `path` starts to load at once when the app opens there, beside
 * the first requests; the others follow when the browser has nothing to do, so going to them is instant.
 */
export function page(load: () => Promise<Loaded>, path: string) {
  let got: Promise<Loaded> | null = null
  const get = () => got ??= load().catch((e) => { got = null; throw e })
  if (here === path || here.startsWith(path + '/')) get().catch(() => undefined)
  else waiting.push(get)
  return lazy(() => get().catch((e) => {
    // After an upgrade the files of the version this tab runs are gone: get the new version, once
    if (Date.now() - Number(sessionStorage.getItem(RELOADED) ?? 0) < 60_000) throw e
    sessionStorage.setItem(RELOADED, String(Date.now()))
    location.reload()
    return new Promise<Loaded>(() => undefined)
  }))
}

/** Downloads the pages nobody opened yet, one at a time. Not on a slow or metered connection. */
export function loadOtherPages() {
  const net = (navigator as { connection?: { saveData?: boolean; effectiveType?: string } }).connection
  if (net?.saveData || (net?.effectiveType && net.effectiveType !== '4g')) return
  const idle = window.requestIdleCallback ?? ((run: () => void) => window.setTimeout(run, 200))
  const next = () => {
    const get = waiting.shift()
    if (get) get().then(() => idle(next), () => undefined) // offline or upgraded: stop, opening the page tries again
  }
  window.setTimeout(() => idle(next), 3000)
}
