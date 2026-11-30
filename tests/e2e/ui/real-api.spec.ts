// The one check here that uses the real API instead of the stand-in.
import { expect, test } from '@playwright/test'

// The application asks who is signed in. Without a cookie the API answers before it looks at a
// database, so none is needed.
test('without a session the real API leads to sign in', async ({ page }) => {
  await page.goto('/tickets')
  await expect(page).toHaveURL('/login')
  await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible()
})
