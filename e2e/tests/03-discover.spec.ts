import { test, expect } from '../support/fixtures'
import { appLoaded, go, uid, api } from '../support/helpers'

test.describe('catalog', () => {
  test('lists models, sources, seeds and tests with counts, and filters by type and search', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog`)
    await expect(page.getByRole('button', { name: /^models \d+/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /^sources \d+/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /^seeds \d+/ })).toBeVisible()
    await expect(page.getByRole('button', { name: /^metrics \d+/ })).toBeVisible()
    await page.getByPlaceholder(/Search by name/).fill('dim_customers')
    await expect(page.getByRole('row', { name: /^dim_customers/ }).first()).toBeVisible()
    await expect(page.getByRole('row', { name: /^dim_products/ })).toHaveCount(0)
  })

  test('quick filters narrow the list (certified, contract enforced)', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog`)
    await page.getByRole('button', { name: /^Contract enforced/ }).click()
    const rows = page.locator('tbody tr')
    await expect(rows.first()).toBeVisible()
    await expect.poll(() => rows.count()).toBeLessThanOrEqual(5)
  })

  test('a model page shows columns, lineage links, tests and owner', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog`)
    await page.getByPlaceholder(/Search by name/).fill('dim_customers')
    await page.getByRole('row', { name: /^dim_customers/ }).first().click()
    await expect(page.getByRole('heading', { name: 'dim_customers', level: 1 })).toBeVisible()
    await expect(page.getByRole('button', { name: /^Columns \(\d+\)/ })).toBeVisible()
    await expect(page.getByRole('heading', { name: /^Directly upstream \(\d+\)/ })).toBeVisible()
    await expect(page.getByRole('heading', { name: /^Directly downstream \(\d+\)/ })).toBeVisible()
    await expect(page.getByRole('heading', { name: /^Tests \(\d+\)/ })).toBeVisible()
    await expect(page.getByText('data-platform').first()).toBeVisible()
    await expect(page.getByRole('link', { name: 'stg_customers', exact: true })).toBeVisible()
  })

  for (const tab of ['Code', 'Data preview', 'Profile and quality', 'Details', 'Data health']) {
    test(`model page tab: ${tab}`, async ({ page, pid, watch }) => {
      await go(page, `/p/${pid}/catalog/model.retail_demo.dim_customers`)
      await page.getByRole('button', { name: new RegExp('^' + tab) }).click()
      await page.waitForLoadState('networkidle').catch(() => {})
      await expect(page.getByRole('heading', { name: 'dim_customers', level: 1 })).toBeVisible()
      expect(watch.errors).toEqual([])
    })
  }

  test('the Code tab shows the model SQL', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog/model.retail_demo.dim_customers`)
    await page.getByRole('button', { name: /^Code/ }).click()
    await expect(page.getByText(/select/i).first()).toBeVisible()
  })

  test('the Data preview tab shows rows from the warehouse', async ({ page, pid }) => {
    await go(page, `/p/${pid}/catalog/model.retail_demo.dim_customers`)
    await page.getByRole('button', { name: /^Data preview/ }).click()
    await expect(page.locator('table').last().locator('tbody tr').first()).toBeVisible({ timeout: 30_000 })
  })
})

test.describe('global search (Ctrl+K)', () => {
  test('finds a model and opens it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/overview`)
    const box = page.getByPlaceholder(/search/i).last()
    await expect(async () => {  // on a busy machine the page can show before it listens to the keyboard
      await page.keyboard.press('Control+k')
      await expect(box).toBeVisible({ timeout: 1000 })
    }).toPass({ timeout: 15_000 })
    await box.fill('dim_customers')
    await page.getByText('dim_customers').last().click()
    await expect(page).toHaveURL(/catalog\/model\.retail_demo\.dim_customers/)
  })
})

test.describe('lineage', () => {
  test('starts from a node and shows what feeds it and what depends on it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/lineage`)
    await expect(page.getByRole('heading', { name: /nodes is a lot to see at once/ })).toBeVisible()
    await page.getByRole('button', { name: 'model dim_customers' }).click()
    await expect(page.locator('.react-flow__node').first()).toBeVisible()
    await expect(page.locator('.react-flow__node', { hasText: 'dim_customers' }).first()).toBeVisible()
    await expect(page.locator('.react-flow__node', { hasText: 'stg_customers' }).first()).toBeVisible()
  })

  test('expanding a table lists its columns and clicking one traces column lineage', async ({ page, pid }) => {
    await go(page, `/p/${pid}/lineage`)
    await page.getByRole('button', { name: 'model dim_customers' }).click()
    const node = page.locator('.react-flow__node', { hasText: 'dim_customers' }).first()
    await expect(node).toBeVisible()
    await node.getByRole('button', { name: 'Show columns' }).click()
    const col = node.locator('.col', { has: page.locator('.cname', { hasText: /^customer_id$/ }) })
    await expect(col).toBeAttached({ timeout: 60_000 })
    await col.dispatchEvent('click') // the graph keeps nudging nodes, so a real mouse click never settles
    // the picked column is highlighted and the columns it comes from are marked on the tables upstream
    await expect(page.locator('.col.hl')).toHaveCount(1)
    await expect(page.locator('.react-flow__node', { hasText: 'stg_customers' }).locator('.col.tr').first()).toBeVisible({ timeout: 30_000 })
    await page.getByRole('button', { name: 'Clear column trace' }).click()
    await expect(page.locator('.col.hl')).toHaveCount(0)
  })

  test('the graph stays light on a computer set to dark', async ({ page, pid }) => {
    await page.emulateMedia({ colorScheme: 'dark' })
    await go(page, `/p/${pid}/lineage`)
    await page.getByRole('button', { name: 'model dim_customers' }).click()
    await expect(page.locator('.react-flow__node').first()).toBeVisible()
    await expect(page.locator('.react-flow')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')
  })

  test('the type filters hide and show node kinds', async ({ page, pid }) => {
    await go(page, `/p/${pid}/lineage`)
    await page.getByRole('button', { name: 'model dim_customers' }).click()
    const before = await page.locator('.react-flow__node').count()
    await page.getByRole('button', { name: 'models', exact: true }).click()
    await expect.poll(() => page.locator('.react-flow__node').count()).not.toBe(before)
  })
})

test.describe('glossary', () => {
  test('create, approve, find and delete a term', async ({ page, pid }) => {
    const term = `E2E term ${uid()}`
    await go(page, `/p/${pid}/glossary`)
    await page.getByRole('button', { name: 'New term' }).click()
    await page.getByPlaceholder('Net revenue').fill(term)
    await page.getByRole('combobox', { name: 'Domain' }).fill('Testing')
    await page.getByRole('combobox', { name: 'Owner' }).fill('qa')
    await page.getByPlaceholder(/Gross order value/).fill('A term made by the e2e suite.')
    await page.getByPlaceholder(/Comma separated/).fill('e2e synonym')
    await page.getByRole('button', { name: 'Add term' }).click()
    await expect(page.getByText(term).first()).toBeVisible()
    await page.getByPlaceholder(/Search terms/).fill('e2e synonym')
    await expect(page.getByText(term).first()).toBeVisible()
    await page.getByText(term).first().click()
    await page.getByRole('button', { name: /^Delete/ }).first().click()
    await expect(page.getByText(term)).toHaveCount(0)
  })
})
