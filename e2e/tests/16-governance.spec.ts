import { test, expect } from '../support/fixtures'
import { api, go, pick, uid, viewEnvironment, waitForIdle } from '../support/helpers'

test.describe('governance', () => {
  test.beforeEach(async ({ page, pid }) => { await go(page, `/p/${pid}/governance`) })

  test('an admin chooses what is masked and who sees it', async ({ page, pid }) => {
    const url = `/api/projects/${pid}/governance/settings`
    const before = (await api(page, 'GET', url)).body
    try {
      const levels = page.getByRole('group', { name: 'Masked levels' })
      await levels.getByRole('checkbox').nth(3).click() // internal
      await expect.poll(async () => (await api(page, 'GET', url)).body.masked_levels).toContain('internal')
      await pick(page, 'People who see the real values', /viewer/i)
      await expect.poll(async () => (await api(page, 'GET', url)).body.unmask_user_ids.length).toBe(1)
      await page.keyboard.press('Escape')
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/masking.png` })
      await expect(page.getByText('Email is not set up yet, so nobody is emailed.')).toBeVisible()
    } finally {
      await api(page, 'PUT', url, before)
    }
  })

  test('a deprecation shows who was not told and why', async ({ page, pid }) => {
    const made = await api(page, 'POST', `/api/projects/${pid}/deprecations`, { uid: 'model.retail_demo.fin_tax_summary', remove_after: '2099-01-01', reason: 'e2e' })
    expect(made.status).toBe(201)
    try {
      await go(page, `/p/${pid}/deprecations`)
      await page.getByText(/not told yet/).click()
      await expect(page.getByText('email is not set up').first()).toBeVisible()
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/told.png` })
      await page.getByRole('button', { name: 'Try to email them again' }).click()
      await expect(page.getByRole('button', { name: 'Try to email them again' })).toBeEnabled()
    } finally {
      await api(page, 'POST', `/api/projects/${pid}/deprecations/${made.body.id}/cancel`, {})
    }
  })
})

test.describe('governance connections', () => {
  test('terms belong together, and show in Explore and on a product', async ({ page, pid }) => {
    const base = `/api/projects/${pid}`, made: number[] = []
    await go(page, `/p/${pid}/glossary`)
    const cat = (await api(page, 'GET', `${base}/metrics/explore`)).body
    const metric = cat.metrics[0]
    const uid = `metric.retail_demo.${metric.name}`
    try {
      const whole = (await api(page, 'POST', `${base}/glossary`, { name: 'E2E whole', definition: 'The bigger number', domain: 'E2E' })).body
      made.push(whole.id)
      await page.reload()
      await page.getByRole('button', { name: 'New term' }).click()
      await page.getByPlaceholder('Net revenue').fill('E2E part')
      await page.getByPlaceholder(/Gross order value/).first().fill('A piece of the bigger number')
      await pick(page, 'Other term', 'E2E whole')
      await page.getByRole('button', { name: 'Add relation' }).click()
      await expect(page.getByText('is part of E2E whole')).toBeVisible()
      await page.getByRole('button', { name: 'Add term' }).click()
      await expect(page.getByRole('heading', { name: 'Belongs with' })).toBeVisible()
      const part = (await api(page, 'GET', `${base}/glossary`)).body.terms.find((t: { name: string }) => t.name === 'E2E part')
      made.push(part.id)
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/glossary.png` })
      await page.getByRole('button', { name: 'E2E whole', exact: true }).click()
      await expect(page.getByText('Includes')).toBeVisible()

      const linked = await api(page, 'PUT', `/api/glossary/${part.id}`, { name: part.name, definition: part.definition, links: [{ unique_id: uid, column: null }] })
      expect(linked.status, JSON.stringify(linked.body)).toBe(200)
      await go(page, `/p/${pid}/metrics?q=${encodeURIComponent(JSON.stringify({ values: [metric.name.toLowerCase()] }))}`)
      await page.getByText('What these words mean (E2E part)').click()
      await expect(page.getByText('A piece of the bigger number')).toBeVisible()
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/explore-terms.png` })
    } finally {
      for (const id of made) await api(page, 'DELETE', `/api/glossary/${id}`)
    }
  })

  test('a raw source is tagged in the app, and Governance shows where the column goes', async ({ page, pid }) => {
    await go(page, `/p/${pid}/governance`)
    const base = `/api/projects/${pid}`
    const nodes = (await api(page, 'GET', `${base}/catalog`)).body.nodes
    const source = nodes.find((n: { resource_type: string; name: string }) => n.resource_type === 'source' && n.name === 'raw_customers') ?? nodes.find((n: { resource_type: string }) => n.resource_type === 'source')
    const column = (await api(page, 'GET', `${base}/catalog/node?uid=${source.unique_id}`)).body.columns.map((c: { name: string }) => c.name).find((c: string) => /name|email|id$/.test(c))
    const key = `${source.unique_id}::${column}`
    try {
      const r = await api(page, 'PUT', `${base}/metadata/node`, { uid: source.unique_id, columns: { [column]: 'pii' } })
      expect(r.status, JSON.stringify(r.body)).toBe(200)
      await go(page, `/p/${pid}/governance`)
      const reach = page.getByRole('region', { name: 'Where sensitive data goes' })
      const more = reach.getByRole('button', { name: /^Show all/ })
      await expect(reach.getByRole('row').nth(1)).toBeVisible()
      if (await more.count()) await more.click()
      await reach.getByRole('button', { name: new RegExp(`${source.name}.${column}$`) }).click()
      await expect(reach.getByText('Starts in')).toBeVisible()
      await reach.scrollIntoViewIfNeeded()
      if (process.env.SHOTS) await reach.screenshot({ path: `${process.env.SHOTS}/reach.png` })
      await go(page, `/p/${pid}/catalog/${source.unique_id}`)
      await page.getByRole('button', { name: 'Edit details' }).click()
      await expect(page.getByText('Column sensitivity')).toBeVisible()
      await expect(page.getByRole('button', { name: 'Save to YAML' })).toBeEnabled()
      await expect(page.getByLabel('Tags')).toHaveCount(0)
    } finally {
      await api(page, 'POST', `${base}/metadata/clear`, { kind: 'column', key })
    }
  })

  test('a domain has a page with everything in it', async ({ page, pid }) => {
    await go(page, `/p/${pid}/governance`)
    const all = page.getByRole('region', { name: 'Domains' })
    await expect(all.getByRole('row').nth(1)).toBeVisible()
    if (process.env.SHOTS) await all.screenshot({ path: `${process.env.SHOTS}/domains.png` })
    const first = all.getByRole('row').nth(1).getByRole('link')
    const name = await first.innerText()
    await first.click()
    await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
    await expect(page.getByRole('region', { name: 'How it connects' })).toBeVisible()
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/domain.png`, fullPage: true })
  })

  test('a contract is edited as a form', async ({ page, pid }) => {
    await go(page, `/p/${pid}/contracts`)
    const base = `/api/projects/${pid}/contracts`
    const draft = (await api(page, 'POST', `${base}/generate`, { target: 'model.retail_demo.fin_tax_summary' })).body
    const made = await api(page, 'POST', base, { yaml: draft.yaml.replace(/^status: .*/m, 'status: draft') })
    expect(made.status, JSON.stringify(made.body)).toBe(201)
    try {
      await go(page, `/p/${pid}/contracts/${draft.name}?tab=file`)
      await page.getByRole('combobox', { name: 'Owner' }).fill('finance@example.com')
      await page.getByRole('textbox', { name: 'Data is never older than' }).fill('24')
      const save = page.getByRole('button', { name: 'Save', exact: true })
      await expect(save).toBeEnabled()
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/contract-form.png`, fullPage: true })
      await save.click()
      // the saved file comes back and the form starts afresh; what the save said stays
      await expect(page.getByRole('button', { name: 'Discard changes' })).toHaveCount(0)
      await page.waitForLoadState('networkidle')
      await expect(page.getByText(/Saved to/)).toBeVisible()
      const now = (await api(page, 'GET', `${base}/${draft.name}`)).body
      expect(now.owner).toBe('finance@example.com')
      expect(now.yaml).toContain('property: freshness')
    } finally {
      await api(page, 'DELETE', `${base}/${draft.name}`)
    }
  })
})

test.describe('governance to do', () => {
  const shot = async (page: import('@playwright/test').Page, name: string, fullPage = false) => {
    if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/${name}.png`, fullPage })
  }

  test.beforeEach(async ({ page, pid }) => {
    await go(page, `/p/${pid}/governance`)
    await viewEnvironment(page, pid, 'Production')
  })

  test('several models get the same team at once', async ({ page, pid }) => {
    await go(page, `/p/${pid}/governance`)
    await page.getByRole('button', { name: 'All models' }).click()
    const table = page.getByRole('table').filter({ has: page.getByLabel('Tick every model') })
    const boxes = table.locator('tbody').getByRole('checkbox')
    await boxes.nth(0).check()
    await boxes.nth(1).check()
    const bar = page.getByRole('group', { name: 'Change the ticked tables' })
    await expect(bar.getByText('2 ticked')).toBeVisible()
    const team = `e2e-${uid()}`
    await bar.getByRole('combobox', { name: 'Team for all' }).fill(team)
    await page.keyboard.press('Escape')
    await shot(page, 'bulk')
    try {
      await bar.getByRole('button', { name: 'Change 2' }).click()
      await expect(page.getByText('Changed 2 tables')).toBeVisible()
      await expect(table.getByRole('cell', { name: team })).toHaveCount(2)
    } finally {
      const set = (await api(page, 'GET', `/api/projects/${pid}/metadata/overrides`)).body.filter((o: { value: string }) => o.value === team)
      for (const o of set) await api(page, 'POST', `/api/projects/${pid}/metadata/clear`, { kind: o.kind, key: o.key, field: o.field })
    }
  })

  test('a suggestion is waved away and brought back', async ({ page, pid }) => {
    await go(page, `/p/${pid}/governance`)
    const panel = page.locator('.panel', { has: page.getByRole('heading', { name: 'Suggested sensitive columns' }) })
    const row = panel.getByRole('row').first()
    const name = (await row.locator('b.mono').innerText())
    await row.getByRole('button', { name: 'Not sensitive' }).click()
    await panel.getByText('1 marked as not sensitive').click()
    await shot(page, 'waved')
    await expect(panel.locator('details').getByText(name)).toBeVisible()
    await panel.getByRole('button', { name: 'Suggest again' }).click()
    await expect(panel.locator('details')).toHaveCount(0)
  })

  test('the list shows whose an item is, and access is reviewed', async ({ page, pid }) => {
    await go(page, `/p/${pid}/todo`)
    const whose = page.getByRole('group', { name: 'Whose' })
    await whose.getByRole('button', { name: /^Everyone's/ }).click()
    await expect(page.locator('main tbody tr').first()).toBeVisible()
    await shot(page, 'todo')
    await whose.getByRole('button', { name: /^Nobody's/ }).click()
    await page.getByRole('button', { name: 'Review who has access' }).click()
    const still = page.getByRole('button', { name: /is still right/ })
    await expect(still.first()).toBeVisible()
    await still.first().click()
    await expect(page.getByText(/^by /).first()).toBeVisible()
    await page.getByRole('heading', { name: 'Reviews and reminders' }).scrollIntoViewIfNeeded()
    await shot(page, 'todo-access')
  })
})

test('in Development a change of several models lands in the YAML files, and dbt reads them', async ({ page, pid }) => {
  test.setTimeout(180_000)
  const file = 'models/marts/finance/_finance.yml'
  await go(page, `/p/${pid}/governance`)
  await viewEnvironment(page, pid, 'Development')
  const before = (await api(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(file)}`)).body.content as string
  const [one, two] = [...before.matchAll(/^ {2}- name: (\w+)/gm)].map((m) => m[1])
  const domain = `e2e-${uid()}`
  await waitForIdle(page, pid)
  try {
    await go(page, `/p/${pid}/governance`)
    await page.getByRole('button', { name: 'All models' }).click()
    for (const name of [one, two]) await page.getByLabel(`Tick ${name}`, { exact: true }).check()
    const bar = page.getByRole('group', { name: 'Change the ticked tables' })
    await bar.getByRole('combobox', { name: 'Domain for all' }).fill(domain)
    await page.keyboard.press('Escape')
    await bar.getByRole('button', { name: 'Change 2' }).click()
    await expect(page.getByText('dbt has read the change.')).toBeVisible({ timeout: 90_000 })
    await expect(page.getByRole('cell', { name: domain })).toHaveCount(2)
    const after = (await api(page, 'GET', `/api/projects/${pid}/files/content?path=${encodeURIComponent(file)}`)).body.content as string
    expect(after.split(`domain: ${domain}`)).toHaveLength(3)
  } finally {
    await waitForIdle(page, pid)
    await api(page, 'PUT', `/api/projects/${pid}/files/content`, { path: file, content: before })
    await api(page, 'POST', `/api/projects/${pid}/runs/command`, { text: 'parse' })
    await waitForIdle(page, pid)
  }
})

test.describe('on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } })
  test('a contract warning says what is wrong, and See the checks brings the checks into view', async ({ page, pid }) => {
    await go(page, `/p/${pid}/contracts`)
    const base = `/api/projects/${pid}/contracts`
    const node = 'model.retail_demo.dim_stores'
    const yaml = (await api(page, 'POST', `${base}/generate`, { target: node })).body.yaml
    expect((await api(page, 'POST', base, { yaml })).status).toBe(201)
    try {
      await api(page, 'POST', `${base}/check`, { names: ['dim_stores'] })
      const wrong = page.locator('.problems').getByText('Add a support channel')
      await expect(async () => { // health is kept for a few seconds
        await go(page, `/p/${pid}/catalog/${node}`)
        await expect(wrong).toBeVisible({ timeout: 2000 })
      }).toPass({ timeout: 40_000 })
      const see = page.getByRole('button', { name: 'See the checks' })
      const checks = page.locator('.hsignal').filter({ hasText: 'Data contract' })
      for (let i = 0; i < 2; i++) { // the second time the tab is open already
        await see.scrollIntoViewIfNeeded()
        if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/why-${i}.png` })
        await see.click()
        await expect(checks).toBeInViewport()
      }
      await page.waitForTimeout(600)
      if (process.env.SHOTS) await page.screenshot({ path: `${process.env.SHOTS}/why-checks.png` })
      await checks.getByRole('link', { name: 'Open the contract dim_stores' }).click()
      await expect(page.getByRole('heading', { name: 'dim_stores' })).toBeVisible()
    } finally {
      await api(page, 'DELETE', `${base}/dim_stores`)
    }
  })
})

test.describe('text sizes', () => {
  for (const [name, viewport, size, small] of [['a computer', { width: 1440, height: 900 }, '13.5px', '12.5px'], ['a phone', { width: 390, height: 844 }, '14.5px', '13.5px']] as const) {
    test(`the terms of a contract read like the rest of the app on ${name}`, async ({ page, pid }) => {
      await page.setViewportSize(viewport)
      await go(page, `/p/${pid}/contracts`)
      const base = `/api/projects/${pid}/contracts`
      const draft = (await api(page, 'POST', `${base}/generate`, { target: 'model.retail_demo.dim_stores' })).body
      expect((await api(page, 'POST', base, { yaml: draft.yaml })).status).toBe(201)
      try {
        await go(page, `/p/${pid}/contracts/${draft.name}?tab=file`)
        const form = page.locator('.cf')
        const sizes = (css: string) => form.locator(css).evaluateAll((els) => [...new Set(els.map((e) => `${getComputedStyle(e).fontSize} ${getComputedStyle(e).fontWeight}`))])
        await expect(form.getByRole('combobox', { name: 'Owner' })).toBeVisible()
        expect(await sizes('.grid input, .grid select, textarea')).toEqual([`${size} 400`])
        expect(await sizes('label, .cf-label')).toEqual([`${small} 560`])
        // nothing sticks out of the card
        expect(await form.evaluate((e) => e.scrollWidth <= e.clientWidth + 1)).toBe(true)
      } finally {
        await api(page, 'DELETE', `${base}/${draft.name}`)
      }
    })
  }
})
