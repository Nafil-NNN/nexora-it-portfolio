import { expect, test } from '@playwright/test'

test('frontend shell renders with styles and no console errors', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text())
  })
  page.on('pageerror', (error) => errors.push(error.message))
  // A stand-in signed-in account: a real refusal would be logged as an error by the browser.
  await page.route('**/api/v1/auth/me', (route) =>
    route.fulfill({
      json: {
        user: { id: 1, email: 'user1@example.com', full_name: 'Synthetic User', role: 'employee', must_change_password: false },
        csrf_token: 'synthetic-csrf',
        session_ref: 'syntheticRef'.padEnd(43, '_'),
      },
    }),
  )
  // What the dashboard reads.
  await page.route('**/api/v1/dashboard', (route) =>
    route.fulfill({ json: { by_status: { open: 0, in_progress: 0, resolved: 0, closed: 0 }, total: 0 } }),
  )
  await page.route('**/api/v1/tickets?*', (route) =>
    route.fulfill({ json: { items: [], page: 1, page_size: 5, total: 0 } }),
  )

  await page.goto('/')

  const heading = page.getByRole('heading', { level: 1, name: 'Dashboard' })
  await expect(heading).toBeVisible()
  await expect(page.getByText('Nothing here yet')).toBeVisible()
  // Only true if Tailwind generated the utility classes.
  await expect(heading).toHaveCSS('font-size', '30px')
  await expect(heading).toHaveCSS('font-weight', '700')
  expect(errors).toEqual([])
})

test('browser reaches the API through the development proxy', async ({ page }) => {
  await page.goto('/')

  const result = await page.evaluate(async () => {
    const response = await fetch('/api/v1/health')
    return { status: response.status, body: await response.json() }
  })

  expect(result).toEqual({ status: 200, body: { status: 'ok' } })
})

// Neither request carries a session, so no database is needed.
test('the development proxy passes the browser Origin to the API', async ({ page, request }) => {
  await page.goto('/')

  const sameOrigin = await page.evaluate(async () => {
    const response = await fetch('/api/v1/auth/logout', { method: 'POST' })
    return { status: response.status, body: await response.json() }
  })
  const foreignOrigin = await request.post('/api/v1/auth/logout', {
    headers: { origin: 'http://evil.example' },
  })

  // 401: the Origin was accepted and there is no session. 403: the Origin was refused.
  expect(sameOrigin.status).toBe(401)
  expect(sameOrigin.body.error.code).toBe('UNAUTHENTICATED')
  expect(foreignOrigin.status()).toBe(403)
  expect((await foreignOrigin.json()).error.code).toBe('CSRF_FAILED')
})
