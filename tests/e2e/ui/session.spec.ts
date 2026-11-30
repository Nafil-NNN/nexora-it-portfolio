import { account, expect, heading, notify, ok, reference, refusal, revisit, signedOut, stored, test, type Role } from './support'

const SIGN_OUT = 'POST /auth/logout'

test('a visitor is sent to sign in', async ({ page, api }) => {
  api.me(signedOut)
  await page.goto('/tickets')
  await expect(page).toHaveURL('/login')
  await expect(heading(page, 'Sign in')).toBeVisible()
  await expect(page).toHaveTitle('Sign in · NEXORA IT')
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)
  await expect(page.getByText('Your session ended')).toHaveCount(0)
})

test('not reaching the server is not shown as being signed out', async ({ page, api }) => {
  api.me({ status: 500, body: { error: { code: 'INTERNAL_ERROR', message: 'x', details: [] } } })
  await page.goto('/tickets')
  await expect(heading(page, 'Cannot reach the server')).toBeVisible()
  await expect(page).toHaveURL('/tickets')

  api.me(account())
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(heading(page, 'Tickets')).toBeVisible()
})

const PAGES: [string, string, Role[]][] = [
  ['/', 'Dashboard', ['employee', 'it_support', 'admin']],
  ['/tickets', 'Tickets', ['employee', 'it_support', 'admin']],
  ['/tickets/new', 'New ticket', ['employee']],
  ['/tickets/7', 'Ticket #7', ['employee', 'it_support', 'admin']],
  ['/admin/users', 'Users', ['admin']],
  ['/admin/users/new', 'New user', ['admin']],
  ['/admin/users/3', 'User #3', ['admin']],
]

for (const role of ['employee', 'it_support', 'admin'] as const) {
  test(`each route for ${role}: shown or refused, and a refused one requests nothing`, async ({ page, api }) => {
    api.me(account(1, role))
    for (const [path, title, allowed] of PAGES) {
      const before = api.calls.length
      await page.goto(path)
      await expect(heading(page, allowed.includes(role) ? title : 'You do not have access')).toBeVisible()
      if (!allowed.includes(role)) {
        await page.waitForTimeout(300)
        expect(api.calls.slice(before).filter((call) => call.key !== 'GET /auth/me')).toEqual([])
      }
    }
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link')).toHaveText(
      role === 'admin' ? ['Dashboard', 'Tickets', 'Users'] : ['Dashboard', 'Tickets'],
    )
    for (const path of ['/no/such/page', '/tickets/abc']) {
      await page.goto(path)
      await expect(heading(page, 'Not found')).toBeVisible()
    }
  })
}

test('a temporary password allows only changing it or signing out', async ({ page, api }) => {
  api.me(account(1, 'admin', true))
  for (const path of ['/', '/tickets', '/admin/users', '/login']) {
    await page.goto(path)
    await expect(page).toHaveURL('/change-password')
  }
  await expect(heading(page, 'Change password')).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Main' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
})

test('signing out sends the token once and forgets the page', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users')
  await expect(heading(page, 'Users')).toBeVisible()
  api.on(SIGN_OUT, { status: 204 })
  api.me(signedOut)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL('/login')
  await expect(page.getByText('Your session ended')).toHaveCount(0)
  const sent = api.calls.filter((call) => call.key === SIGN_OUT)
  expect(sent).toHaveLength(1)
  expect(sent[0].headers['x-csrf-token']).toBe('synthetic-csrf-1')

  // The next account starts at the dashboard, not on the page of the one that left.
  api.me(account(2, 'employee'))
  await revisit(page)
  await expect(page).toHaveURL('/')
})

test('a refused or unclear sign-out says only what is known, and is not repeated', async ({ page, api }) => {
  api.me(account())
  await page.goto('/tickets')

  api.on(SIGN_OUT, refusal(409, 'CONCURRENT_UPDATE'))
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toHaveText('You are still signed in. The service is busy. Try again.')

  api.on(SIGN_OUT, 'network')
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toHaveText(
    'Sign-out was not confirmed. At the last check you were still signed in, which does not show what became of the request. You can try again.',
  )
  await expect(heading(page, 'Tickets')).toBeVisible()
  await page.waitForTimeout(500)
  expect(api.count(SIGN_OUT)).toBe(2) // one for each click
  const keys = api.calls.map((call) => call.key)
  expect(keys.lastIndexOf('GET /auth/me')).toBeGreaterThan(keys.lastIndexOf(SIGN_OUT)) // checked afterwards
})

const renewed = { ...account(), csrf_token: 'synthetic-csrf-renewed' }
const REFUSED = 'You are still signed in. The request was refused and nothing was done. Try again.'
const tokens = (calls: { key: string; headers: Record<string, string> }[]) =>
  calls.filter((c) => c.key === SIGN_OUT).map((c) => c.headers['x-csrf-token'])

test('a refused token is not sent again, even for the same account with a new session', async ({ page, api }) => {
  api.me(account())
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  api.on(SIGN_OUT, refusal(403, 'CSRF_FAILED'))
  api.me(renewed)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toHaveText(REFUSED)
  await page.waitForTimeout(500)
  expect(api.count(SIGN_OUT)).toBe(1)

  // The user asks again: only now is it sent, with the new token.
  api.on(SIGN_OUT, { status: 204 })
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL('/login')
  expect(tokens(api.calls)).toEqual(['synthetic-csrf-1', 'synthetic-csrf-renewed'])
})

test('a notification during a sign-out that is then refused is looked at, and nothing is sent again', async ({ page, api }) => {
  api.me(account())
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  const logout = api.hold(SIGN_OUT)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect.poll(() => api.count(SIGN_OUT)).toBe(1)
  const before = api.count(CHECK)
  await notify(page)
  api.me(renewed)
  logout(refusal(403, 'CSRF_FAILED'))
  await expect(page.getByRole('alert')).toHaveText(REFUSED)
  await expect(heading(page, 'Dashboard')).toBeVisible()
  await expect.poll(() => api.count(CHECK)).toBe(before + 2) // after the refusal, and for the notification
  await page.waitForTimeout(500)
  expect(api.count(SIGN_OUT)).toBe(1)
})

test('a refused token is not retried for a different account', async ({ page, api }) => {
  api.me(account(1))
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  api.on(SIGN_OUT, refusal(403, 'CSRF_FAILED'))
  api.me(account(2))
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByText('Synthetic User 2')).toBeVisible()
  await page.waitForTimeout(500)
  expect(api.count(SIGN_OUT)).toBe(1) // the other account was not signed out
  await expect(page.getByRole('alert')).toHaveCount(0) // nothing of the first account's to tell
})

for (const [name, first] of [
  ['the check after it', undefined],
  ['a retry after a failed check', 'network'],
] as const) {
  test(`an unclear sign-out says nothing to another account found by ${name}`, async ({ page, api }) => {
    api.me(account(1))
    await page.goto('/tickets')
    await expect(heading(page, 'Tickets')).toBeVisible()
    api.on(SIGN_OUT, 'network')
    api.me(first ?? account(2))
    await page.getByRole('button', { name: 'Sign out' }).click()
    if (first) {
      await expect(heading(page, CANNOT_CONFIRM)).toBeVisible()
      api.me(account(2))
      await page.getByRole('button', { name: 'Retry' }).click()
    }
    await expect(page.getByText('Synthetic User 2')).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expect(page.getByText('Synthetic User 1')).toHaveCount(0)
    expect(api.count(SIGN_OUT)).toBe(1)

    // Nor does it come back with the account that asked.
    api.me(account(1))
    await revisit(page)
    await expect(page.getByText('Synthetic User 1')).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
  })
}

// The shared cookie changes without this tab being told.
const MISMATCH = refusal(409, 'SESSION_MISMATCH')
const CHANGED = 'You are still signed in. Your session changed, so nothing was done. Try again.'
const sentWith = (calls: { key: string; headers: Record<string, string> }[], key: string) =>
  calls.filter((call) => call.key === key).map((call) => call.headers['x-session-ref'])

test('another account behind the cookie: fenced, then shown as itself, and not signed out', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users')
  await expect(heading(page, 'Users')).toBeVisible()
  api.on(SIGN_OUT, MISMATCH)
  const answer = api.hold(CHECK)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(heading(page, 'Please wait')).toBeAttached()
  await expect(heading(page, 'Users')).toBeHidden()

  answer(ok(account(2)))
  await expect(page.getByText('Synthetic User 2')).toBeVisible()
  await expect(page.getByText('Synthetic User 1')).toHaveCount(0)
  await expect(heading(page, 'You do not have access')).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await page.waitForTimeout(500)
  expect(sentWith(api.calls, SIGN_OUT)).toEqual([reference('1')]) // once, for the old session only
  expect(sentWith(api.calls, CHECK).every((value) => value === undefined)).toBe(true)
})

test('the same account with a new session: said, and sent again only when asked', async ({ page, api }) => {
  api.me(account())
  await page.goto('/tickets')
  await expect(heading(page, 'Tickets')).toBeVisible()
  api.on(SIGN_OUT, MISMATCH)
  api.me({ ...account(), session_ref: reference('1-renewed') })
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toHaveText(CHANGED)
  await expect(heading(page, 'Tickets')).toBeVisible()
  await page.waitForTimeout(500)
  expect(api.count(SIGN_OUT)).toBe(1)

  expect(await stored(page)).toEqual({ local: [], session: [], databases: [], cookie: '' })
  expect(await page.content()).not.toContain('syntheticRef')

  api.on(SIGN_OUT, { status: 204 })
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL('/login')
  expect(sentWith(api.calls, SIGN_OUT)).toEqual([reference('1'), reference('1-renewed')])
})

test('a notice about one role is not kept for another', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/tickets')
  api.on(SIGN_OUT, refusal(409, 'CONCURRENT_UPDATE'))
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  api.me(account(1, 'employee'))
  await revisit(page)
  await expect(page.getByRole('link', { name: 'Users' })).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('a visitor page is hidden while it is checked whether somebody has signed in', async ({ page, api }) => {
  api.me(signedOut)
  await page.goto('/login')
  await expect(heading(page, 'Sign in')).toBeVisible()

  const before = api.count(CHECK)
  const older = api.hold(CHECK)
  await revisit(page)
  await expect(page.getByRole('status').filter({ hasText: 'Checking who is signed in…' })).toBeVisible()
  await expect(heading(page, 'Sign in')).toBeHidden()
  await expect.poll(() => api.count(CHECK)).toBe(before + 1)

  const newer = api.hold(CHECK)
  await notify(page)
  await expect.poll(() => api.count(CHECK)).toBe(before + 2)
  older(signedOut) // overtaken: it does not show the page again
  await page.waitForTimeout(500)
  await expect(heading(page, 'Sign in')).toBeHidden()

  newer(ok(account(2)))
  await expect(page.getByText('Synthetic User 2')).toBeVisible()
  await expect(page).toHaveURL('/')
})

for (const [cause, start] of [
  ['the tab is shown again', revisit],
  ['another tab reports a change', notify],
] as const) {
  test(`a visitor stays fenced when ${cause} and the check fails`, async ({ page, api }) => {
    api.me(signedOut)
    await page.goto('/login')
    await expect(heading(page, 'Sign in')).toBeVisible()
    api.me('network')
    await start(page)
    await expect(heading(page, CANNOT_CONFIRM)).toBeVisible()
    await expect(heading(page, 'Sign in')).toBeHidden()
    await expect(page).toHaveURL('/login')
    api.me(signedOut)
    await page.getByRole('button', { name: 'Retry' }).click()
    await expect(heading(page, 'Sign in')).toBeVisible()
    await expect(heading(page, CANNOT_CONFIRM)).toHaveCount(0)
  })
}

test('an ended session is said, and signing in again returns to the page', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users?page=2')
  await expect(heading(page, 'Users')).toBeVisible()

  api.me(signedOut)
  await revisit(page)
  await expect(page).toHaveURL('/login')
  await expect(page.getByRole('status')).toHaveText('Your session ended. Sign in again.')

  api.me(account(1, 'admin'))
  await revisit(page)
  await expect(page).toHaveURL('/admin/users?page=2')
})

test('another tab signing out and a different account signing in is noticed', async ({ page, context, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users')
  const other = await context.newPage()
  await other.goto('/')
  await expect(heading(other, 'Dashboard')).toBeVisible()
  await expect(page.getByText('Synthetic User 1')).toBeVisible()

  api.on(SIGN_OUT, { status: 204 })
  api.me(account(2, 'employee')) // what the shared cookie belongs to from now on
  await other.getByRole('button', { name: 'Sign out' }).click()

  await expect(page.getByText('Synthetic User 2')).toBeVisible()
  await expect(page.getByText('Synthetic User 1')).toHaveCount(0)
  await expect(heading(page, 'You do not have access')).toBeVisible()
})

test('another tab signing out ends this one too', async ({ page, context, api }) => {
  api.me(account())
  await page.goto('/tickets')
  const other = await context.newPage()
  await other.goto('/')
  await expect(heading(other, 'Dashboard')).toBeVisible()

  api.on(SIGN_OUT, { status: 204 })
  api.me(signedOut)
  await other.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL('/login')
})

test('nothing about the session is stored in the browser or shown', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/')
  await page.getByRole('link', { name: 'Users' }).click()
  await expect(heading(page, 'Users')).toBeVisible()
  await revisit(page)
  expect(await stored(page)).toEqual({ local: [], session: [], databases: [], cookie: '' })
  expect(await page.content()).not.toContain('synthetic-csrf')
})

test('the keyboard reaches the content, and the new heading after a navigation', async ({ page, api }) => {
  api.me(account())
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()

  await page.keyboard.press('Tab')
  const skip = page.getByRole('link', { name: 'Skip to content' })
  await expect(skip).toBeFocused()
  await expect(skip).toBeInViewport()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('main')).toBeFocused()

  await page.getByRole('link', { name: 'Tickets' }).focus()
  await page.keyboard.press('Enter')
  await expect(heading(page, 'Tickets')).toBeFocused()
  await expect(page.getByRole('link', { name: 'Tickets' })).toHaveAttribute('aria-current', 'page')
})

const CHECK = 'GET /auth/me'
const CANNOT_CONFIRM = 'Cannot confirm who is signed in'
const serverError = refusal(500, 'INTERNAL_ERROR')

test('an unclear sign-out with a failed check shows nothing until a check succeeds', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users')
  await expect(heading(page, 'Users')).toBeVisible()
  api.on(SIGN_OUT, 'network')
  api.me('network')
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(heading(page, CANNOT_CONFIRM)).toBeVisible()
  await expect(page.getByRole('alert').first()).toHaveText(
    'Sign-out was not confirmed. Who is signed in must be checked before trying again.',
  )
  await expect(heading(page, 'Users')).toBeHidden()
  await expect(page.getByText('Synthetic User 1')).toBeHidden()
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)

  api.me(account(1, 'admin'))
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(heading(page, 'Users')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign out' })).toBeVisible()
  expect(api.count(SIGN_OUT)).toBe(1) // never repeated by itself
})

test('an unclear sign-out that had happened ends up signed out', async ({ page, api }) => {
  api.me(account())
  await page.goto('/tickets')
  await expect(heading(page, 'Tickets')).toBeVisible()
  api.on(SIGN_OUT, serverError)
  api.me(signedOut)
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page).toHaveURL('/login')
  expect(api.count(SIGN_OUT)).toBe(1)
})

test('while another tab changes the session, nothing of this one is shown or usable', async ({ page, context, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users')
  const other = await context.newPage()
  await other.goto('/')
  await expect(heading(other, 'Dashboard')).toBeVisible()
  await expect(heading(page, 'Users')).toBeVisible()

  api.on(SIGN_OUT, { status: 204 })
  const answer = api.hold(CHECK)
  await other.getByRole('button', { name: 'Sign out' }).click()

  await expect(page.getByRole('status').filter({ hasText: 'Checking who is signed in…' })).toBeVisible()
  await expect(heading(page, 'Users')).toBeHidden()
  await expect(page.getByText('Synthetic User 1')).toBeHidden()
  await expect(page.getByRole('link', { name: 'Tickets' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Sign out' })).toHaveCount(0)
  await expect(page).toHaveURL('/admin/users') // nothing is decided before the answer

  answer(signedOut)
  await expect(page).toHaveURL('/login')
})

test('a check that fails hides the page; the same account then finds it again', async ({ page, api }) => {
  api.me(account(1, 'admin'))
  await page.goto('/admin/users')
  await expect(heading(page, 'Users')).toBeVisible()
  api.me(serverError)
  await revisit(page)
  await expect(heading(page, CANNOT_CONFIRM)).toBeVisible()
  await expect(heading(page, 'Users')).toBeHidden()
  await expect(page).toHaveURL('/admin/users')
  api.me(account(1, 'admin'))
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(heading(page, 'Users')).toBeVisible()
  await expect(heading(page, CANNOT_CONFIRM)).toHaveCount(0)
})

test('a check gives the focus back to the same account', async ({ page, api }) => {
  api.me(account())
  await page.goto('/tickets')
  await expect(heading(page, 'Tickets')).toBeVisible()
  for (const control of [page.getByRole('link', { name: 'Tickets' }), page.getByRole('button', { name: 'Sign out' })]) {
    await control.focus()
    const answer = api.hold(CHECK)
    await revisit(page)
    await expect(page.getByText('Checking who is signed in…')).toBeVisible()
    await expect(control).toHaveCount(0)
    answer(ok(account()))
    await expect(control).toBeFocused()
  }
})

test('only the newest of two checks is used', async ({ page, api }) => {
  api.me(account(1))
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  const before = api.count(CHECK)
  const older = api.hold(CHECK)
  await revisit(page)
  await expect.poll(() => api.count(CHECK)).toBe(before + 1)
  const newer = api.hold(CHECK)
  await revisit(page)
  await expect.poll(() => api.count(CHECK)).toBe(before + 2)
  newer(ok(account(2)))
  await expect(page.getByText('Synthetic User 2')).toBeVisible()
  older(ok(account(1)))
  await page.waitForTimeout(500)
  await expect(page.getByText('Synthetic User 2')).toBeVisible()
  await expect(page.getByText('Synthetic User 1')).toHaveCount(0)
})

for (const [name, body] of [
  ['an empty object', {}],
  ['a list', []],
  ['an unknown role', { ...account(), user: { ...account().user, role: 'owner' } }],
  ['no token', { user: account().user }],
  ['no session reference', { ...account(), session_ref: undefined }],
] as const) {
  test(`a session answer with ${name} is not taken as an account`, async ({ page, api }) => {
    api.me(ok(body))
    await page.goto('/tickets')
    await expect(heading(page, 'Cannot reach the server')).toBeVisible()
    await expect(page).toHaveURL('/tickets')
  })
}

test('a sign-out answered with the wrong status is not believed', async ({ page, api }) => {
  api.me(account())
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  api.on(SIGN_OUT, ok({}))
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toContainText('Sign-out was not confirmed.')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  expect(api.count(SIGN_OUT)).toBe(1)
})

test('a server error that names the token is not a refusal to retry', async ({ page, api }) => {
  api.me(account())
  await page.goto('/')
  await expect(heading(page, 'Dashboard')).toBeVisible()
  api.on(SIGN_OUT, refusal(500, 'CSRF_FAILED'))
  await page.getByRole('button', { name: 'Sign out' }).click()
  await expect(page.getByRole('alert')).toContainText('Sign-out was not confirmed.')
  await page.waitForTimeout(500)
  expect(api.count(SIGN_OUT)).toBe(1)
})

test('signing in again does not follow a page that does not exist', async ({ page, api }) => {
  api.me(signedOut)
  await page.goto('/no/such/page')
  await expect(page).toHaveURL('/login')
  api.me(account())
  await revisit(page)
  await expect(page).toHaveURL('/')
})
