import { test, expect } from '../support/fixtures'
import { USERS } from '../support/env'
import { go, appLoaded, field } from '../support/helpers'

test.describe('sign-in', () => {
  test.use({ storageState: { cookies: [], origins: [] } })

  test('signed-out visitors see the sign-in form, not the app', async ({ page }) => {
    await page.goto('/')
    await expect(page.getByRole('button', { name: /sign in/i })).toBeVisible()
    await expect(page.getByText('Your projects')).toHaveCount(0)
  })

  test('wrong password is rejected with a message', async ({ page }) => {
    await page.goto('/')
    await field(page, 'Username').fill(USERS.admin.username)
    await field(page, 'Password').fill('definitely-wrong')
    await page.getByRole('button', { name: /sign in/i }).click()
    await expect(page.getByText(/wrong username or password/i)).toBeVisible()
  })

  test('admin signs in, sees the projects page, and signs out', async ({ page }) => {
    await page.goto('/')
    await field(page, 'Username').fill(USERS.admin.username)
    await field(page, 'Password').fill(USERS.admin.password)
    await page.getByRole('button', { name: /sign in/i }).click()
    await appLoaded(page)
    await expect(page.getByRole('heading', { name: 'Projects', exact: true })).toBeVisible()
    await expect(page.getByRole('main').getByText('Retail demo').first()).toBeVisible()
    // sign out from the user menu
    await page.getByRole('button', { name: 'Your account' }).click()
    await page.getByRole('button', { name: 'Sign out' }).click()
    await expect(page.getByRole('button', { name: /sign in/i })).toBeVisible()
  })

  test('API refuses unauthenticated calls', async ({ request }) => {
    const res = await request.get('/api/projects')
    expect(res.status()).toBe(401)
    const health = await request.get('/api/health')
    expect(health.ok()).toBeTruthy()
  })
})

test.describe('account', () => {
  test('shows my role and lets me create and remove an API token', async ({ page }) => {
    await go(page, '/account')
    await expect(page.getByRole('heading', { name: 'Your account' })).toBeVisible()
    await expect(page.getByText(/Also manage projects, connections, jobs, users/)).toBeVisible()
    await page.getByPlaceholder(/What will use it/).fill('e2e token')
    await page.getByRole('button', { name: 'Create' }).click()
    await expect(page.getByText(/Copy this token now/).first()).toBeVisible()
    const rows = page.getByRole('row', { name: /e2e token/ })
    await expect(rows.first()).toBeVisible()
    const before = await rows.count()
    await rows.first().getByRole('button', { name: 'Delete' }).click()
    await expect(rows).toHaveCount(before - 1)
  })

  test('password change enforces the current password', async ({ page }) => {
    await go(page, '/account')
    await field(page, 'Current password').fill('not-my-password')
    await field(page, 'New password').fill('Another-pass-2!')
    await page.getByRole('button', { name: 'Change password' }).click()
    await expect(page.getByText(/current password is wrong/i)).toBeVisible()
  })
})
