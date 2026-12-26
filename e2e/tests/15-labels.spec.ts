import { test, expect } from '../support/fixtures'
import { api, go, viewEnvironment, waitForIdle } from '../support/helpers'

const MODEL = 'model.retail_demo.fin_tax_summary'
const FILE = 'models/marts/finance/_finance.yml'

test.describe('labels on a model page', () => {
  test('tags, group and access are edited on the page and read by dbt', async ({ page, pid }) => {
    test.setTimeout(180_000)
    await go(page, `/p/${pid}/catalog/${MODEL}`)
    const before = (await api(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(FILE)}`)).body
    await waitForIdle(page, pid)
    try {
      await page.getByRole('button', { name: 'Edit labels' }).click()
      const form = page.locator('.panel').filter({ hasText: 'Details of fin_tax_summary' })
      // what dbt_project.yml sets is shown, not offered as a value of this file
      await expect(form.getByText('#finance · dbt_project.yml')).toBeVisible()
      await expect(form.getByLabel('Group', { exact: true })).toContainText('finance (from dbt_project.yml)')
      await form.getByRole('combobox', { name: 'Tags' }).fill('month-end')
      await page.getByRole('option', { name: 'Add "month-end"' }).click()
      await form.getByLabel('Group', { exact: true }).selectOption('operations')
      await form.getByLabel('Access', { exact: true }).selectOption('protected')
      await form.getByRole('button', { name: 'Save to YAML' }).click()
      await expect(page.getByText('#month-end')).toBeVisible()
      await expect(page.getByText('dbt has read the change.')).toBeVisible({ timeout: 90_000 })
      await page.reload()
      for (const label of ['#month-end', '#finance', 'group: operations', 'protected']) await expect(page.getByText(label, { exact: true }).first()).toBeVisible()
      await go(page, `/p/${pid}/catalog`)
      await expect(page.locator('option', { hasText: 'month-end' })).toHaveCount(1)
      // and off again
      await go(page, `/p/${pid}/catalog/${MODEL}`)
      await page.getByRole('button', { name: 'Edit labels' }).click()
      await page.getByRole('button', { name: 'Remove month-end' }).click()
      await page.getByRole('button', { name: 'Save to YAML' }).click()
      await expect(page.getByText('dbt has read the change.')).toBeVisible({ timeout: 90_000 })
      await expect(page.getByText('#month-end')).toHaveCount(0)
    } finally {
      await waitForIdle(page, pid)
      await api(page, 'PUT', `/api/projects/${pid}/files/content`, { path: FILE, content: before.content })
      await api(page, 'POST', `/api/projects/${pid}/runs/command`, { text: 'parse' })
      await waitForIdle(page, pid)
    }
  })

  test('a change that dbt would refuse is refused before anything is written', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog/model.retail_demo.dim_customers`)
    await page.getByRole('button', { name: 'Edit details' }).click()
    await page.getByLabel('Access', { exact: true }).selectOption('private')
    await page.getByRole('button', { name: 'Save to YAML' }).click()
    await expect(page.getByText(/would be private, but it is read by/)).toBeVisible()
  })

  test('Production offers the governance fields only', async ({ page, pid }) => {
    await go(page, `/p/${pid}`)
    await viewEnvironment(page, pid, 'Production')
    await go(page, `/p/${pid}/catalog/${MODEL}`)
    await expect(page.getByRole('button', { name: 'Edit labels' })).toHaveCount(0)
    await page.getByRole('button', { name: 'Edit details' }).click()
    await expect(page.getByLabel('Status', { exact: true })).toBeVisible()
    await expect(page.getByRole('combobox', { name: 'Tags' })).toHaveCount(0)
    await expect(page.getByText(/change them in Development/)).toBeVisible()
  })
})
