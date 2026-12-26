import { test, expect } from '../support/fixtures'
import { api, go, uid, viewEnvironment } from '../support/helpers'
import { USERS } from '../support/env'

test.describe('people who read data', () => {
  test('a Consumer manages their own account', async ({ page, browser, baseURL }) => {
    await go(page, '/users')
    const username = `reader-${uid()}`, password = 'E2e-reader-pass-1'
    const made = await api(page, 'POST', '/api/users', { username, password, role: 'consumer' })
    expect(made.status).toBe(201)
    const ctx = await browser.newContext({ baseURL, storageState: { cookies: [], origins: [] } })
    try {
      const reader = await ctx.newPage()
      const refused: string[] = []
      reader.on('response', (r) => { if (r.url().includes('/api/me') && r.status() >= 400) refused.push(`${r.status()} ${r.url()}`) })
      await reader.goto('/')
      await reader.locator('input[autocomplete="username"]').fill(username)
      await reader.locator('input[type="password"]').fill(password)
      await reader.getByRole('button', { name: 'Sign in', exact: true }).click()
      await reader.locator('header.topbar').waitFor()
      refused.length = 0 // before signing in, "who am I" is refused
      await reader.goto('/account')
      await expect(reader.getByRole('heading', { name: 'Your account' })).toBeVisible()
      await expect(reader.getByText('No tokens yet')).toBeVisible()
      expect(refused).toEqual([])
    } finally {
      await ctx.close()
      await api(page, 'DELETE', `/api/users/${made.body.id}`)
    }
  })

  test('a Viewer reads a model page without buttons that would be refused', async ({ as, pid }) => {
    const page = await as('viewer')
    await go(page, `/p/${pid}/catalog/model.retail_demo.dim_customers`)
    await page.getByRole('button', { name: 'Profile and quality' }).click()
    await expect(page.getByRole('heading', { name: /Anomaly monitors/ })).toBeVisible()
    for (const name of ['Profile now', 'Profile again', 'Full profile', 'Enable']) await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0)
    await expect(page.getByLabel('Column that tells new rows apart')).toBeDisabled()
  })

  test('a metric page starts on something it has', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog/metric.retail_demo.revenue`)
    await expect(page.getByRole('button', { name: 'Details', exact: true })).toHaveClass(/on/)
    await expect(page.getByRole('button', { name: /^Columns/ })).toHaveCount(0)
  })

  test('a link to a report that is not there says so', async ({ page, pid }) => {
    await go(page, `/p/${pid}/reports?report=/gone-for-good`)
    await expect(page.getByText(/There is no report at/)).toContainText('/gone-for-good')
  })
})

test('a new domain can be the start of a known one', async ({ page, pid }) => {
  await go(page, `/p/${pid}/governance`)
  await viewEnvironment(page, pid, 'Development')
  await page.getByRole('button', { name: 'All models' }).click()
  await page.getByLabel('Tick dim_customers', { exact: true }).check()
  const bar = page.getByRole('group', { name: 'Change the ticked tables' })
  const box = bar.getByRole('combobox', { name: 'Domain for all' })
  await box.click()
  const known = (await bar.getByRole('option').first().innerText()).split('\n')[0]
  const start = known.slice(0, -1)
  await box.fill(start)
  await expect(bar.getByRole('option', { name: known, exact: true })).toBeVisible()
  await bar.getByRole('option', { name: `Use "${start}"` }).click()
  await expect(box).toHaveValue(start)
})

test('a project admin is not offered settings of the whole server', async ({ page, as, pid }) => {
  await go(page, '/users')
  const viewer = (await api(page, 'GET', '/api/users')).body.find((u: { username: string }) => u.username === USERS.viewer.username)
  const granted = await api(page, 'POST', `/api/projects/${pid}/grants`, { principal: 'user', principal_id: viewer.id, role: 'admin' })
  expect(granted.status).toBe(201)
  try {
    const lead = await as('viewer')
    await go(lead, `/p/${pid}/settings`)
    await expect(lead.getByRole('heading', { name: 'Connect GitHub' })).toBeVisible()
    await expect(lead.getByText('Only admins of this Eltmo can change these.')).toBeVisible()
    await expect(lead.getByRole('heading', { name: 'Service account for jobs (all projects)' })).toHaveCount(0)
    await expect(lead.getByRole('button', { name: 'Remove project from Eltmo' })).toHaveCount(0)
  } finally {
    const mine = granted.body.grants.find((g: { principal: string; principal_id: number; role: string }) => g.principal === 'user' && g.principal_id === viewer.id && g.role === 'admin')
    await api(page, 'DELETE', `/api/grants/${mine.id}`)
  }
})

test('the Compliance page has its own help', async ({ page }) => {
  await go(page, '/compliance')
  await page.getByRole('button', { name: 'Your account' }).click()
  await page.getByRole('button', { name: /^Help/ }).click()
  await expect(page.getByRole('dialog', { name: 'Help' }).getByRole('heading', { name: 'Help: Compliance reports' })).toBeVisible()
})
