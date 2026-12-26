import type { Page } from '@playwright/test'
import { test, expect } from '../support/fixtures'
import { go } from '../support/helpers'

/** Keeps the answers to an address back until the returned function is called. */
async function hold(page: Page, url: RegExp) {
  let answer = () => {}
  const held = new Promise<void>((ok) => { answer = ok })
  await page.route(url, async (route) => { await held; await route.continue() })
  return answer
}

test.describe('While a page is loading', () => {
  for (const [name, path, wait, early] of [
    ['Projects', '/', /\/api\/projects$/, 'No projects yet'],
    ['Run history', '/p/:id/jobs?tab=history', /\/runs\?/, 'No runs yet'],
    ['Audit log', '/audit', /\/api\/audit/, 'Nothing recorded yet'],
    ['Lineage', '/p/:id/lineage', /\/api\/.*\/lineage$/, ''],
    ['Data contracts', '/p/:id/contracts', /\/api\/.*\/contracts$/, ''],
    ['Catalog', '/p/:id/catalog', /\/api\/.*\/catalog$/, ''],
  ] as [string, string, RegExp, string][]) {
    test(`${name} shows the logo building itself, then the page`, async ({ page, pid, watch }) => {
      const answer = await hold(page, wait)
      await page.goto(path.replace(':id', String(pid)))
      const mark = page.locator('.page-loading')
      await expect(mark).toBeVisible()
      await expect(mark).toContainText('Loading')
      if (early) await expect(page.getByText(early)).toHaveCount(0)
      // asked again if needed: the mark of the page's download makes way for the mark of its data
      await expect.poll(() => mark.locator('svg > *').evaluateAll((all) => all.flatMap((e) => e.getAnimations()).length)).toBe(5)
      answer()
      await expect(mark).toHaveCount(0)
      expect(watch.errors).toEqual([])
    })
  }

  test('it stands still for people who turned motion off', async ({ page, pid }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    const answer = await hold(page, /\/api\/.*\/catalog$/)
    await page.goto(`/p/${pid}/catalog`)
    await expect(page.locator('.page-loading')).toBeVisible()
    expect(await page.locator('.page-loading svg > *').evaluateAll((all) => all.flatMap((e) => e.getAnimations()).length)).toBe(0)
    answer()
    await expect(page.locator('.page-loading')).toHaveCount(0)
  })

  test('a list that cannot be loaded says why instead of loading forever', async ({ page }) => {
    await page.route(/\/api\/audit/, (route) => route.fulfill({ status: 500, json: { detail: 'The database is busy' } }))
    await go(page, '/audit')
    await expect(page.getByText('Could not load this page: The database is busy')).toBeVisible()
    await expect(page.locator('.page-loading')).toHaveCount(0)
  })

  test('a page whose files are gone after an upgrade reloads the app once and opens', async ({ page, pid }) => {
    let gone = 0
    await page.route(/\/assets\/Glossary-.*\.js$/, (route) => gone++ ? route.continue() : route.fulfill({ status: 404, body: '' }))
    await go(page, `/p/${pid}/catalog`)
    let loads = 0
    page.on('load', () => { loads++ })
    await page.goto(`/p/${pid}/glossary`)
    await expect(page.getByRole('heading', { name: 'Business glossary' })).toBeVisible()
    expect(gone).toBeGreaterThan(1)
    expect(loads).toBeLessThanOrEqual(2)
  })

  test('the first page does not download the others', async ({ page, pid }) => {
    const scripts: string[] = []
    page.on('request', (r) => { if (/\/assets\/.*\.js$/.test(r.url())) scripts.push(r.url()) })
    await go(page, `/p/${pid}/overview`)
    expect(scripts.filter((s) => /\/(Develop|Reports|Lineage)-/.test(s))).toEqual([])
  })
})
