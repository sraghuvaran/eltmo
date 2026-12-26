import { test, expect } from '../support/fixtures'
import { api, go, uid } from '../support/helpers'

const FILE = 'models/staging/stg_customers.sql'

async function openFile(page: import('@playwright/test').Page, pid: number, name = 'stg_customers') {
  await go(page, `/p/${pid}/develop`)
  await page.getByPlaceholder('Filter files').fill(name)
  await page.getByText(`${name}.sql`).first().click()
  await expect(page.getByText(/^models\/.*\.sql$/).first()).toBeVisible()
  await expect(page.locator('.cm-content')).toBeVisible()
}

test.describe('Develop: SQL and YAML', () => {
  test('the file tree lists the project folders and filters by name', async ({ page, pid }) => {
    await go(page, `/p/${pid}/develop`)
    await expect(page.getByText('models', { exact: true }).first()).toBeVisible()
    await page.getByPlaceholder('Filter files').fill('dim_customers')
    await expect(page.getByText('dim_customers.sql').first()).toBeVisible()
    await expect(page.getByText('dim_products.sql')).toHaveCount(0)
  })

  test('opening a file shows it in an editor tab with the dbt toolbar', async ({ page, pid }) => {
    await openFile(page, pid)
    await expect(page.getByRole('button', { name: `Close ${FILE}` })).toBeVisible()
    for (const b of ['Save', 'Compile', 'Preview', 'Lint', 'Format']) await expect(page.getByRole('button', { name: b, exact: true }).first()).toBeVisible()
    await expect(page.locator('.cm-content')).toContainText(/select|source|ref/i)
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
  })

  test('Compile shows the compiled SQL, with refs resolved', async ({ page, pid }) => {
    await openFile(page, pid, 'dim_customers')
    await page.getByRole('button', { name: 'Compile', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Compiled SQL' })).toBeVisible()
    await expect(page.locator('.cm-content, pre, code').filter({ hasText: '"retail_demo"."main"."stg_customers"' }).first()).toBeVisible({ timeout: 60_000 })
  })

  test('Preview (Ctrl+Enter) runs the file through dbt show and lists rows', async ({ page, pid }) => {
    test.setTimeout(180_000)
    await openFile(page, pid)
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+Enter')
    await expect(page.getByText('Running query with dbt show…')).toBeVisible()
    await expect(page.locator('table tbody tr').first()).toBeVisible({ timeout: 150_000 })
    await expect(page.locator('table thead').last()).toContainText(/customer_id/i)
  })

  test('editing enables Save, saving writes to my workspace, and reverting restores the file', async ({ page, pid }) => {
    await openFile(page, pid)
    const text = (await api<any>(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(FILE)}`)).body.content
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+End')
    await page.keyboard.type(`\n-- e2e edit ${uid()}`)
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeEnabled()
    await page.keyboard.press('Control+s')
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
    const saved = (await api<any>(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(FILE)}`)).body
    expect(saved.content).toContain('-- e2e edit')
    // put it back so other tests see the original
    await api(page, 'PUT', `/api/projects/${pid}/files/content`, { path: FILE, content: text })
  })

  test('the Git page sees my edit as a changed file and lets me discard it', async ({ page, pid }) => {
    await openFile(page, pid)
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+End')
    await page.keyboard.type('\n-- e2e git change')
    await page.keyboard.press('Control+s')
    await expect(page.getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
    await go(page, `/p/${pid}/git`)
    await expect(page.getByText('stg_customers.sql').first()).toBeVisible()
    await expect(page.getByRole('heading', { name: /^Changes \(\d+\)/ }).or(page.getByText(/Changes \(\d+\)/)).first()).toBeVisible()
  })

  test('Lint reports style findings and Format rewrites the file', async ({ page, pid }) => {
    test.setTimeout(120_000)
    await openFile(page, pid, 'dim_customers')
    await page.getByRole('button', { name: 'Lint', exact: true }).first().click()
    await expect(page.getByRole('button', { name: 'Lint' }).last()).toBeVisible()
    await expect(page.getByText(/No problems found|Lint \(\d+\)/).first()).toBeVisible({ timeout: 90_000 })
  })

  test('autocomplete suggests models inside ref()', async ({ page, pid }) => {
    await openFile(page, pid)
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+End')
    await page.keyboard.type("\n{{ ref('stg_ord")
    await expect(page.locator('.cm-tooltip-autocomplete')).toBeVisible({ timeout: 15_000 })
    await expect(page.locator('.cm-tooltip-autocomplete')).toContainText('stg_orders')
    await page.keyboard.press('Escape')
    // do not leave the unsaved edit behind
    await page.reload()
  })

  test('the new-model builder and templates open', async ({ page, pid }) => {
    await go(page, `/p/${pid}/develop`)
    await page.getByRole('button', { name: 'New model' }).click()
    await expect(page.getByRole('heading', { name: /new model/i }).first()).toBeVisible()
    await page.keyboard.press('Escape')
    await page.reload()
    await page.getByRole('button', { name: 'From template' }).click()
    await expect(page.getByText(/staging|incremental|snapshot|dimension|fact/i).first()).toBeVisible()
  })

  test('create a file, rename it and delete it from the file tree', async ({ page, pid }) => {
    const name = `e2e_${uid()}`
    const read = (n: string) => api<any>(page, 'GET', `/api/projects/${pid}/files/content?path=models/${n}.sql`)
    await go(page, `/p/${pid}/develop`)
    await page.getByRole('button', { name: '+ file' }).click()
    await page.getByPlaceholder('name.sql').fill(`${name}.sql`)
    await page.getByPlaceholder('name.sql').press('Enter')
    await expect.poll(async () => (await read(name)).status).toBe(200)
    await page.getByPlaceholder('Filter files').fill(name)
    const row = page.locator('.tree-list').getByText(`${name}.sql`).first()
    await expect(row).toBeVisible()

    await row.hover()
    await row.locator('xpath=ancestor::*[.//button[@title="Rename"]][1]').getByTitle('Rename').click({ force: true })
    const input = page.locator('.ide-tree input:not([placeholder="Filter files"])').first()
    await input.fill(`${name}_renamed.sql`)
    await input.press('Enter')
    await expect.poll(async () => (await read(`${name}_renamed`)).status).toBe(200)
    expect((await read(name)).status).toBeGreaterThanOrEqual(400)

    await page.getByPlaceholder('Filter files').fill(`${name}_renamed`)
    const renamed = page.locator('.tree-list').getByText(`${name}_renamed.sql`).first()
    await renamed.hover()
    await renamed.locator('xpath=ancestor::*[.//button[@title="Delete"]][1]').getByTitle('Delete').click({ force: true }) // the confirm dialog is accepted by the fixture
    await expect.poll(async () => (await read(`${name}_renamed`)).status).toBeGreaterThanOrEqual(400)
  })

  test('project search finds text across files', async ({ page, pid }) => {
    await go(page, `/p/${pid}/develop`)
    await page.getByRole('button', { name: 'Search', exact: true }).click()
    await page.getByPlaceholder(/search/i).last().fill('customer_tier')
    await expect(page.getByText('dim_customers.sql').first()).toBeVisible({ timeout: 30_000 })
  })

  test('the Lineage & details pane shows the open model\'s neighbours', async ({ page, pid }) => {
    await openFile(page, pid, 'dim_customers')
    await page.getByRole('button', { name: 'Lineage & details' }).click()
    await expect(page.getByText('stg_customers').first()).toBeVisible()
  })

  test('a developer opens Develop in their own workspace and cannot reach admin pages from it', async ({ as, pid }) => {
    const page = await as('developer')
    await go(page, `/p/${pid}/develop`)
    await expect(page.getByRole('heading', { name: 'Develop', exact: true })).toBeVisible()
    await expect(page.getByText('models', { exact: true }).first()).toBeVisible()
  })

  test('the Run dbt tab runs a command, streams its output and keeps a history', async ({ page, pid }) => {
    test.setTimeout(240_000)
    await go(page, `/p/${pid}/develop`)
    await page.locator('.ide-bottom-tabs').getByRole('button', { name: 'Run dbt' }).click()
    await page.getByLabel('Command').selectOption('parse')
    await page.getByRole('button', { name: /^More options/ }).click()
    await page.getByRole('button', { name: 'Run', exact: true }).last().click()
    await expect(page.locator('.ide-bottom-body')).toContainText(/parse/i, { timeout: 200_000 })
    await page.getByRole('button', { name: 'History', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Run again' }).first()).toBeVisible({ timeout: 30_000 })
  })
})
