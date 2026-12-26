import { test as base, expect, type Page } from '@playwright/test'
import { meta, statePath, type Role } from './env'

export { expect }

/** Problems the browser reported while a test ran: uncaught exceptions and 5xx API answers. */
export interface Watch { errors: string[]; serverErrors: string[] }

interface Fixtures {
  pid: number
  /** Open a page signed in as the given role (its own browser context). */
  as: (role: Role) => Promise<Page>
  watch: Watch
}

export const test = base.extend<Fixtures>({
  storageState: async ({}, use) => use(statePath('admin')),
  pid: async ({}, use) => use(meta().projectId),
  as: async ({ browser, baseURL }, use) => {
    const pages: Page[] = []
    await use(async (role: Role) => {
      const ctx = await browser.newContext({ storageState: statePath(role), baseURL, viewport: { width: 1440, height: 900 } })
      const page = await ctx.newPage()
      page.on('dialog', (d) => { if (d.type() !== 'prompt') d.accept().catch(() => {}) })
      pages.push(page)
      return page
    })
    for (const p of pages) await p.context().close()
  },
  // The app confirms destructive actions with window.confirm(); accept them unless a test handles dialogs itself.
  page: async ({ page }, use) => {
    page.on('dialog', (d) => { if (d.type() !== 'prompt') d.accept().catch(() => {}) })
    await use(page)
  },
  watch: async ({ page }, use) => {
    const w: Watch = { errors: [], serverErrors: [] }
    page.on('pageerror', (e) => w.errors.push(e.message))
    page.on('response', (r) => {
      if (r.url().includes('/api/') && r.status() >= 500) w.serverErrors.push(`${r.status()} ${r.request().method()} ${r.url()}`)
    })
    await use(w)
  },
})
