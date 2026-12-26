import { expect, type Page } from '@playwright/test'

/** The top bar is there once the app has loaded. */
export async function appLoaded(page: Page) {
  await expect(page.locator('header.topbar')).toBeVisible()
}

export async function go(page: Page, url: string) {
  await page.goto(url)
  await appLoaded(page)
}

/** Menu link by its label. */
export const nav = (page: Page, label: string) => page.getByRole('link', { name: label, exact: true })

/** Names of the pages in the menu, in order. */
export async function menuLinks(page: Page): Promise<string[]> {
  await page.waitForLoadState('networkidle').catch(() => {})
  // "All pages" lists everything this person can open
  await page.getByRole('button', { name: 'All pages' }).click()
  return page.locator('.all-pages .pop-panel a').allInnerTexts().then((t) => t.map((s) => s.trim()).filter(Boolean))
}

/** Call the app's API from the signed-in browser session. */
export async function api<T = any>(page: Page, method: string, url: string, body?: unknown): Promise<{ status: number; body: T }> {
  return page.evaluate(
    async ({ method, url, body }) => {
      const res = await fetch(url, {
        method,
        headers: { 'X-Requested-With': 'eltmo', ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
        body: body !== undefined ? JSON.stringify(body) : undefined,
      })
      const text = await res.text()
      let parsed: any = text
      try { parsed = JSON.parse(text) } catch { /* plain text */ }
      return { status: res.status, body: parsed }
    },
    { method, url, body },
  )
}

/** A short unique suffix so repeated runs against one server don't collide. */
export const uid = () => Math.random().toString(36).slice(2, 8)

/** The input that follows a visible label text (the app's labels are not linked with `for`). */
export const field = (page: Page, label: string, nth = 0) =>
  page.locator(`xpath=(//*[normalize-space(text())="${label}"])[${nth + 1}]/following::*[self::input or self::textarea or self::select][1]`)

/** Choose an option in a searchable Combobox (type to filter, click the match). */
export async function pick(page: Page, ariaLabel: string, text: string | RegExp) {
  await page.getByRole('combobox', { name: ariaLabel }).first().click()
  await page.getByRole('option', { name: text }).first().click()
}

/** Pick which environment the signed-in person is viewing ("" = Development), the way the top bar picker does. */
export async function viewEnvironment(page: Page, pid: number, name: string) {
  const envs = await api<any[]>(page, 'GET', `/api/projects/${pid}/environments`)
  const env = envs.body.find((e) => e.name === name)
  await page.evaluate(([key, id]) => (id ? localStorage.setItem(key, id) : localStorage.removeItem(key)), [`eltmo.env.${pid}`, env ? String(env.id) : ''])
}

/** Wait until a job run has left queued/running/awaiting-approval; returns its final status. */
export async function waitForJobRun(page: Page, id: number | string, timeout = 240_000): Promise<string> {
  let status = ''
  await expect.poll(async () => {
    status = (await api(page, 'GET', `/api/job-runs/${id}`)).body.status
    return ['queued', 'running', 'awaiting_approval', 'pending'].includes(status)
  }, { timeout, intervals: [1000, 2000, 3000] }).toBe(false)
  return status
}

/** The panel (card) that contains the given heading. */
export const section = (page: Page, heading: string) =>
  page.getByRole('heading', { name: heading, exact: true }).locator('xpath=ancestor::*[contains(@class,"panel")][1]')

/** Wait until no dbt/dlt run is going in the admin's workspace (the app allows one at a time per workspace). */
export async function waitForIdle(page: Page, pid: number, timeout = 120_000) {
  await expect.poll(async () => {
    const runs = (await api<any[]>(page, 'GET', `/api/projects/${pid}/runs?scope=mine`)).body
    return (Array.isArray(runs) ? runs : []).some((r) => ['running', 'queued', 'pending'].includes(r.status))
  }, { timeout }).toBe(false)
}
