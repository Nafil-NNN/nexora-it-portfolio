import { expect, test, type Page } from '@playwright/test'
import process from 'node:process'

// Runs only through backend/scripts/run_e2e.py, against a freshly seeded nexora_e2e.
// There is no user interface yet, so the requests are made from the page: the browser sends
// the Origin and keeps the session cookie, and everything goes through the development proxy.

async function signIn(page: Page, email: string, password: string) {
  return page.evaluate(
    async ([email, password]) => {
      const response = await fetch('/api/v1/auth/login', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ email, password }),
      })
      return { status: response.status, body: await response.json() }
    },
    [email, password] as const,
  )
}

// Requests made under a session name it; /auth/me does not need to.
async function read(page: Page, path: string, sessionRef?: string) {
  return page.evaluate(
    async ([path, sessionRef]) => {
      const headers: Record<string, string> = sessionRef ? { 'x-session-ref': sessionRef } : {}
      const response = await fetch(path!, { headers })
      return { status: response.status, body: await response.json() }
    },
    [path, sessionRef] as const,
  )
}

async function signOut(page: Page, session: { csrf_token: string; session_ref: string }) {
  return page.evaluate(
    async ([csrf, sessionRef]) => {
      const response = await fetch('/api/v1/auth/logout', {
        method: 'POST',
        headers: { 'x-csrf-token': csrf, 'x-session-ref': sessionRef },
      })
      return response.status
    },
    [session.csrf_token, session.session_ref] as const,
  )
}

test('the administrator sees the seeded counts', async ({ page }) => {
  await page.goto('/')
  const signedIn = await signIn(page, process.env.E2E_ADMIN_EMAIL!, process.env.E2E_ADMIN_PASSWORD!)
  expect(signedIn.status).toBe(200)
  expect(signedIn.body.user.role).toBe('admin')

  const dashboard = await read(page, '/api/v1/dashboard', signedIn.body.session_ref)
  expect(dashboard.body).toEqual({
    by_status: { open: 9, in_progress: 6, resolved: 4, closed: 5 },
    total: 24,
    unassigned: 6,
  })

  expect(await signOut(page, signedIn.body)).toBe(204)
  expect((await read(page, '/api/v1/auth/me')).status).toBe(401)
})

test('an employee sees only their own eight tickets', async ({ page }) => {
  await page.goto('/')
  const signedIn = await signIn(page, 'aina.demo@example.com', process.env.E2E_DEMO_PASSWORD!)
  expect(signedIn.status).toBe(200)
  expect(signedIn.body.user.must_change_password).toBe(false)

  const list = await read(page, '/api/v1/tickets?page_size=100', signedIn.body.session_ref)
  expect(list.body.total).toBe(8)
  const requesters = new Set(list.body.items.map((t: { requester: { id: number } }) => t.requester.id))
  expect([...requesters]).toEqual([signedIn.body.user.id])
  expect((await read(page, '/api/v1/users', signedIn.body.session_ref)).status).toBe(403)

  expect(await signOut(page, signedIn.body)).toBe(204)
})

test('a deactivated account cannot sign in', async ({ page }) => {
  await page.goto('/')
  const refused = await signIn(page, 'lina.demo@example.com', process.env.E2E_DEMO_PASSWORD!)
  expect(refused.status).toBe(401)
  expect(refused.body.error.code).toBe('INVALID_CREDENTIALS')
})
