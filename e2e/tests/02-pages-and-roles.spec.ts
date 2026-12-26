import { test, expect } from '../support/fixtures'
import { PAGES, url } from '../support/pages'
import { appLoaded, go, menuLinks, viewEnvironment } from '../support/helpers'

const rank = { viewer: 0, developer: 1, admin: 2 }

test.describe('every page loads for an admin without errors', () => {
  for (const p of PAGES) {
    test(`${p.project ? 'project ' : ''}/${p.path || ''} (${p.heading})`, async ({ page, pid, watch }) => {
      await page.goto(url(p, pid))
      await appLoaded(page)
      await expect(page.getByRole('heading', { name: p.heading, exact: typeof p.heading === 'string' }).first()).toBeVisible()
      await page.waitForLoadState('networkidle').catch(() => {})
      expect(watch.errors, 'uncaught browser errors').toEqual([])
      expect(watch.serverErrors, 'API 5xx answers').toEqual([])
    })
  }
})

for (const role of ['developer', 'viewer'] as const) {
  test.describe(`${role}: what they can and cannot open`, () => {
    test(`pages above ${role} are bounced to a page they can use`, async ({ as, pid }) => {
      const page = await as(role)
      for (const p of PAGES.filter((x) => rank[x.role] > rank[role] && x.path !== 'welcome')) {
        await page.goto(url(p, pid))
        await appLoaded(page)
        await page.waitForLoadState('networkidle').catch(() => {})
        const heading = typeof p.heading === 'string' ? p.heading : p.heading.source
        await expect(page.getByRole('heading', { name: p.heading, exact: true }), `${role} should not see "${heading}" at ${url(p, pid)}`).toHaveCount(0)
        expect(new URL(page.url()).pathname, `${url(p, pid)} should redirect`).not.toBe(new URL(url(p, pid), 'http://x').pathname)
      }
    })

    test(`pages ${role} may open do load`, async ({ as, pid }) => {
      const page = await as(role)
      const errors: string[] = []
      page.on('pageerror', (e) => errors.push(e.message))
      await page.goto('/')
      await appLoaded(page)
      for (const p of PAGES.filter((x) => rank[x.role] <= rank[role])) {
        // Catalog, lineage and the rest read built artifacts: people without a built workspace look at Production
        await viewEnvironment(page, pid, ['develop', 'git', 'sql'].includes(p.path) ? '' : 'Production')
        await page.goto(url(p, pid))
        await appLoaded(page)
        await expect(page.getByRole('heading', { name: p.heading, exact: typeof p.heading === 'string' }).first(), url(p, pid)).toBeVisible()
      }
      expect(errors).toEqual([])
    })

    test(`${role} does not see admin links in the menu`, async ({ as, pid }) => {
      const page = await as(role)
      await page.goto(`/p/${pid}/overview`)
      await appLoaded(page)
      const links = await menuLinks(page)
      for (const hidden of ['Users', 'Audit log', 'Sign-in', 'API tokens', 'Usage and limits', 'Versions and upgrades', 'Runners and backups', 'Connections', 'Access'])
        expect(links, hidden).not.toContain(hidden)
      expect(links).toContain('SQL')
      if (role === 'viewer') for (const hidden of ['Develop', 'Git']) expect(links, hidden).not.toContain(hidden)
      else for (const shown of ['Develop', 'SQL', 'Git']) expect(links, shown).toContain(shown)
    })
  })
}

test('admin APIs refuse a developer and a viewer', async ({ as }) => {
  for (const role of ['developer', 'viewer'] as const) {
    const page = await as(role)
    await page.goto('/')
    await appLoaded(page)
    for (const path of ['/api/users', '/api/audit', '/api/tokens/all']) {
      const status = await page.evaluate(async (u) => (await fetch(u, { headers: { 'X-Requested-With': 'eltmo' } })).status, path)
      expect([401, 403, 404], `${role} ${path}`).toContain(status)
    }
  }
})

test('an API call without the anti-CSRF header is refused', async ({ page }) => {
  await page.goto('/')
  const status = await page.evaluate(async () => (await fetch('/api/users', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).status)
  expect(status).toBe(403)
})

test.describe('pane with the pages of an area', () => {
  test('it lists the pages, keeps the width a person chose, and is a row on a phone', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog`)
    const pane = page.getByRole('navigation', { name: 'Discover' })
    await expect(pane.getByRole('link', { name: 'Catalog' })).toHaveClass(/active/)
    await pane.getByRole('link', { name: 'Lineage' }).click()
    await expect(page.getByRole('heading', { name: 'Lineage', exact: true })).toBeVisible()
    const width = async () => (await pane.boundingBox())!.width
    const wide = await width()
    await page.getByRole('button', { name: 'Narrow the menu' }).click()
    expect(await width()).toBeLessThan(wide / 2)
    await page.reload()
    await expect(page.getByRole('button', { name: 'Widen the menu' })).toBeVisible()
    await expect(pane.getByRole('link', { name: 'Glossary' })).toBeVisible()
    // a narrow screen has no room for a pane: the same pages are a row above the page
    await page.setViewportSize({ width: 390, height: 844 })
    await expect(page.getByRole('button', { name: 'Widen the menu' })).toBeHidden()
    expect((await pane.boundingBox())!.height).toBeLessThan(60)
    await expect(pane.getByRole('link', { name: 'Lineage' })).toBeVisible()
  })
})
