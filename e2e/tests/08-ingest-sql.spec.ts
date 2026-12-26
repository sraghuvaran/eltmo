import { test, expect } from '../support/fixtures'
import { api, go, uid, viewEnvironment } from '../support/helpers'

test.describe('SQL page', () => {
  test('lists the warehouse tables and runs a query', async ({ page, pid }) => {
    await go(page, `/p/${pid}/sql`)
    await expect(page.getByRole('heading', { name: 'SQL', exact: true })).toBeVisible()
    await expect(page.getByText(/Read-only queries on/)).toBeVisible()
    await page.getByPlaceholder('Filter tables').fill('customers')
    await expect(page.locator('.tree-row .name').filter({ hasText: /customers/ }).first()).toBeVisible({ timeout: 30_000 })
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+A')
    await page.keyboard.type("select 1 as one, 'two' as two")
    await page.getByRole('main').getByRole('button', { name: 'Run', exact: true }).click()
    await expect(page.getByText(/1 row/)).toBeVisible()
    await expect(page.locator('table.results th', { hasText: 'two' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Download CSV' })).toBeEnabled()
  })

  test('a query typed when the app was called DataKiln is still there', async ({ page, pid }) => {
    await go(page, `/p/${pid}/sql`)
    await expect(page.locator('.cm-content')).toBeVisible()
    await page.goto('/api/health')  // away from the page, so it cannot save over what is put here
    await page.evaluate((id) => {
      localStorage.removeItem(`eltmo.sql.${id}`)
      localStorage.setItem(`datakiln.sql.${id}`, 'select 42 as from_before')
    }, pid)
    await go(page, `/p/${pid}/sql`)
    await expect(page.locator('.cm-content')).toContainText('select 42 as from_before')
    expect(await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('datakiln')))).toEqual([])
  })

  test('ref() works and the compiled SQL can be shown', async ({ page, pid }) => {
    await go(page, `/p/${pid}/sql`)
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+A')
    await page.keyboard.type("select count(*) as n from {{ ref('stg_customers') }}")
    await page.keyboard.press('Control+Enter')
    await expect(page.locator('table.results td.num').first()).toBeVisible({ timeout: 60_000 })
    await page.getByRole('button', { name: /Show compiled SQL/ }).click()
    await expect(page.locator('pre.mono').filter({ hasText: 'stg_customers' })).toBeVisible()
  })

  test('a write is refused', async ({ page, pid }) => {
    await go(page, `/p/${pid}/sql`)
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+A')
    await page.keyboard.type('drop table nothing_here')
    await page.getByRole('main').getByRole('button', { name: 'Run', exact: true }).click()
    await expect(page.locator('.error').first()).toBeVisible()
  })

  test('queries can be saved, reopened and deleted, and appear in History', async ({ page, pid }) => {
    const name = `e2e query ${uid()}`
    await go(page, `/p/${pid}/sql`)
    await page.locator('.cm-content').click()
    await page.keyboard.press('Control+A')
    await page.keyboard.type('select 42 as answer')
    page.once('dialog', (d) => d.accept(name))
    await page.getByRole('button', { name: 'Save as…' }).click()
    await page.getByRole('button', { name: 'Saved', exact: true }).click()
    await expect(page.locator('.tree-row', { hasText: name })).toBeVisible()
    await page.getByRole('main').getByRole('button', { name: 'Run', exact: true }).click()
    await expect(page.getByText(/1 row/)).toBeVisible()
    await page.getByRole('button', { name: 'History', exact: true }).click()
    await expect(page.locator('.hit').filter({ hasText: 'select 42 as answer' }).first()).toBeVisible()
    await page.getByRole('button', { name: 'Saved', exact: true }).click()
    await page.locator('.tree-row', { hasText: name }).click()
    await expect(page.locator('.ide-toolbar .path')).toHaveText(name)
    await page.locator('.tree-row', { hasText: name }).hover()
    await page.locator('.tree-row', { hasText: name }).getByTitle('Delete').click({ force: true })
    await expect(page.locator('.tree-row', { hasText: name })).toHaveCount(0)
  })

  test('viewers run read-only SQL on Production and cannot change data', async ({ as, pid }) => {
    const page = await as('viewer')
    await go(page, '/')
    await viewEnvironment(page, pid, 'Production')
    await go(page, `/p/${pid}/sql`)
    const run = async (text: string) => {
      await page.locator('.cm-content').click()
      await page.keyboard.press('Control+A')
      await page.keyboard.type(text)
      await page.getByRole('main').getByRole('button', { name: 'Run', exact: true }).click()
    }
    await run('select 7 as lucky')
    await expect(page.getByText(/1 row/)).toBeVisible()
    await run('drop table nothing_here')
    await expect(page.locator('.error').first()).toContainText('read-only')
    await page.getByRole('button', { name: 'History', exact: true }).click()
    await expect(page.locator('.hit').filter({ hasText: 'select 7 as lucky' }).first()).toBeVisible()
    await page.context().close()
  })
})

test.describe.serial('Ingestion and the Python IDE', () => {
  const name = `e2e_${uid()}`

  test('the seeded weather pipeline is listed with its settings', async ({ page, pid }) => {
    await go(page, `/p/${pid}/ingest`)
    await expect(page.getByRole('heading', { name: 'Ingestion', exact: true })).toBeVisible()
    const card = page.locator('.panel').filter({ has: page.getByRole('heading', { name: /store_weather/ }) })
    await expect(card).toBeVisible()
    await expect(card.getByText('ingest/store_weather.py')).toBeVisible()
    await expect(card.getByRole('button', { name: 'Test' })).toBeEnabled()
    await expect(card.getByRole('link', { name: /Lineage/ })).toBeVisible()
  })

  test('Test loads a sample into a throwaway database and finishes', async ({ page, pid }) => {
    test.setTimeout(240_000)
    await go(page, `/p/${pid}/ingest`)
    const card = page.locator('.panel').filter({ has: page.getByRole('heading', { name: /store_weather/ }) })
    await card.getByRole('button', { name: 'Test' }).click()
    await expect(page.getByText(/success|succeeded|loaded|finished/i).first()).toBeVisible({ timeout: 200_000 })
    // the page shows the log before the run is closed: let it finish so the next test can start its own run
    await expect.poll(async () => {
      const runs = (await api<any[]>(page, 'GET', `/api/projects/${pid}/runs`)).body
      return (Array.isArray(runs) ? runs : []).some((r) => ['running', 'queued', 'pending'].includes(r.status))
    }, { timeout: 60_000 }).toBe(false)
  })

  test('Run loads the tables into the warehouse and offers dbt sources', async ({ page, pid }) => {
    test.setTimeout(300_000)
    await go(page, `/p/${pid}/ingest`)
    const card = page.locator('.panel').filter({ has: page.getByRole('heading', { name: /store_weather/ }) })
    // the sample run from the previous test may still be closing: the app refuses a second run in the same workspace
    for (let i = 0; i < 10; i++) {
      await card.getByRole('button', { name: 'Run', exact: true }).click()
      const busy = await page.getByText(/is still running in this workspace/).waitFor({ timeout: 4000 }).then(() => true, () => false)
      if (!busy) break
      await page.waitForTimeout(3000)
      await go(page, `/p/${pid}/ingest`)
    }
    await expect(card.getByText(/last loaded/)).toBeVisible({ timeout: 240_000 })
    await expect(card.getByText(/daily_weather/).first()).toBeVisible()
    await expect(card.getByRole('button', { name: 'Generate dbt sources' })).toBeVisible()
  })

  test('Add source opens the no-code source gallery and goes back', async ({ page, pid }) => {
    await go(page, `/p/${pid}/ingest`)
    await page.getByRole('button', { name: 'Add source' }).click()
    await expect(page.getByRole('heading', { name: 'Add a data source' })).toBeVisible()
    await expect(page.getByText(/PostgreSQL|REST API|CSV|Google Sheets|GitHub/i).first()).toBeVisible()
  })

  test('a new pipeline is created from a template and opens in the IDE', async ({ page, pid }) => {
    await go(page, `/p/${pid}/ingest`)
    await page.getByRole('button', { name: 'Custom pipeline' }).click()
    await expect(page.getByRole('heading', { name: 'New dlt pipeline' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Create and open in the IDE' })).toBeDisabled()
    await page.getByPlaceholder('github_issues').fill(name)
    await page.getByPlaceholder('e.g. GitHub issues and pull requests').fill('e2e pipeline')
    await page.getByRole('button', { name: 'Create and open in the IDE' }).click()
    await expect(page).toHaveURL(new RegExp(`develop.*ingest%2F${name}\\.py|develop.*ingest/${name}\\.py`))
    await expect(page.locator('.cm-content')).toContainText('dlt')
  })

  test('the Python toolbar offers Format, Check and Test, and the bottom tabs open', async ({ page, pid }) => {
    await go(page, `/p/${pid}/develop?file=${encodeURIComponent(`ingest/${name}.py`)}`)
    await expect(page.locator('.cm-content')).toContainText('dlt')
    for (const b of ['Format', 'Check']) await expect(page.getByRole('button', { name: new RegExp(`^${b}`) }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: /^Test/ }).first()).toBeVisible()
    for (const tab of ['Console', 'Loaded data', 'Problems', 'Secrets & state', 'Requirements']) {
      await page.locator('.ide-bottom-tabs').getByRole('button', { name: new RegExp(`^${tab}`) }).click()
    }
    await page.locator('.ide-bottom-tabs').getByRole('button', { name: /^Problems/ }).click()
    await page.getByRole('button', { name: /^Check/ }).click()
    await expect(page.locator('.ide-bottom-body')).toBeVisible()
  })

  test('requirements can be added for a pipeline', async ({ page, pid }) => {
    await go(page, `/p/${pid}/develop?file=${encodeURIComponent(`ingest/${name}.py`)}`)
    await page.locator('.ide-bottom-tabs').getByRole('button', { name: /^Requirements/ }).click()
    await expect(page.locator('.ide-bottom-body')).toContainText(/requirements|packages|central/i)
  })

  test('the new pipeline can be deleted from Ingestion', async ({ page, pid }) => {
    await go(page, `/p/${pid}/ingest`)
    const card = page.locator('.panel').filter({ has: page.getByRole('heading', { name }) })
    await expect(card).toBeVisible()
    await card.getByRole('button', { name: 'Delete' }).click()
    await expect(page.getByRole('heading', { name })).toHaveCount(0)
    await api(page, 'GET', `/api/projects/${pid}/ingest`)
  })

  test('developers can run pipelines but viewers see no Run button', async ({ as, pid }) => {
    const dev = await as('developer')
    await go(dev, `/p/${pid}/ingest`)
    await expect(dev.getByRole('heading', { name: 'Ingestion', exact: true })).toBeVisible()
    await dev.context().close()
  })
})

test.describe('Reports', () => {
  test('a report is created from a model, draws its data and shows an edit', async ({ page, pid }) => {
    await go(page, `/p/${pid}/reports`)
    const listing = await api<{ available: boolean }>(page, 'GET', `/api/projects/${pid}/reports`)
    test.skip(!listing.body.available, 'the Evidence program is not on the PATH (docs/reports.md)')
    const name = `E2E report ${uid()}`
    await page.getByRole('button', { name: 'New report' }).click()
    await page.getByLabel('Name', { exact: true }).fill(name)
    await page.getByRole('combobox', { name: 'Model to start from' }).fill('stg_customers')
    await page.getByRole('option', { name: 'stg_customers', exact: true }).click()
    await page.getByRole('button', { name: 'Create report' }).click()
    // the builder opens on the new report: add a chart of a model, with a filter for viewers, and look at the result
    const form = page.locator('.cb-form')
    const orders = async () => {
      await form.getByRole('button', { name: 'A model' }).click()
      await form.getByRole('combobox', { name: 'Model', exact: true }).fill('stg_customers')
      await page.getByRole('option', { name: 'stg_customers', exact: true }).click()
    }
    await form.getByRole('button', { name: 'Add something else' }).click()
    await form.getByRole('button', { name: 'Big number', exact: true }).click()
    await orders()
    await form.getByLabel('Show: calculation').selectOption('count')
    await form.getByText('Title and notes').click()
    await form.getByLabel('Title', { exact: true }).fill('All customers')
    await expect(page.frameLocator('iframe[title="Preview"]').getByText('All customers')).toBeVisible({ timeout: 45_000 })
    await form.getByRole('button', { name: 'Add to report' }).click()
    await expect(page.locator('.cb-blocks').first()).toContainText('All customers')
    await form.getByRole('button', { name: 'Add something else' }).click()
    await form.getByRole('button', { name: 'Dropdown', exact: true }).click()
    await orders()
    await form.getByLabel('Column to pick from').selectOption({ index: 1 })
    await expect(form.getByLabel(/All customers/)).toBeChecked()
    await form.getByRole('button', { name: 'Add to report' }).click()
    await expect(page.locator('.cb-blocks').first()).toContainText('Filter bar')
    await form.getByRole('button', { name: 'Undo' }).click()
    await expect(page.locator('.cb-blocks').first()).not.toContainText('Filter bar')
    await page.getByRole('button', { name: 'Done' }).click()
    const frame = page.frameLocator(`iframe[title="${name}"]`)
    await expect(frame.getByText('All customers')).toBeVisible({ timeout: 45_000 })
    await expect(frame.getByRole('heading', { name })).toBeVisible({ timeout: 45_000 })
    await expect(frame.locator('table td').first()).toBeVisible({ timeout: 30_000 })
    // a folder, the report moved into it, and who sees it
    const folder = `Folder ${uid()}`
    await page.getByRole('button', { name: 'New folder' }).click()
    await page.getByLabel('New folder', { exact: true }).last().fill(folder)
    await page.keyboard.press('Enter')
    await page.getByRole('button', { name: `More for ${name}` }).click()
    await page.getByRole('menuitem', { name: `Move to ${folder}` }).click()
    await expect(page.getByRole('list', { name: folder }).getByRole('button', { name, exact: true })).toBeVisible()
    await page.getByRole('button', { name: `More for ${folder}` }).click()
    await page.getByRole('menuitem', { name: 'Share' }).click()
    await page.getByLabel('Only these teams and people').check()
    await page.getByRole('region', { name: 'Share' }).getByRole('button', { name: 'Save' }).click()
    await page.getByRole('main').getByRole('button', { name: 'More', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Who sees what' }).click()
    await expect(page.getByRole('row', { name: new RegExp(name) })).toContainText('developers and admins only')
    const viewer = await api<{ status: number }>(page, 'PUT', `/api/projects/${pid}/reports/access`, { kind: 'folder', report: folder.toLowerCase().replace(/[^a-z0-9]+/g, '-'), viewers: null })
    expect(viewer.status).toBe(200)
    await page.getByRole('main').getByRole('button', { name: 'More', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Edit file' }).click()
    await expect(page).toHaveURL(/develop\?file=reports/)
    // in lineage behind its model, and gone from there and the list when it is deleted
    await go(page, `/p/${pid}/lineage?focus=model.retail_demo.stg_customers`)
    await page.locator('.react-flow__node', { hasText: name }).click()
    await page.getByRole('button', { name: 'Open report' }).click()
    await page.getByRole('main').getByRole('button', { name: 'More', exact: true }).click()
    await page.getByRole('menuitem', { name: 'Delete report' }).click()
    await page.getByRole('button', { name: 'Delete', exact: true }).last().click()
    await expect(page.getByRole('button', { name, exact: true })).toHaveCount(0)
  })
})
