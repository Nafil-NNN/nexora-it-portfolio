import { expect, test, type BrowserContext, type Page } from '@playwright/test'
import { randomBytes } from 'node:crypto'
import process from 'node:process'

// Real sessions (scenarios S1-S6): real browser cookies, the real API and a seeded
// nexora_e2e. Runs only through backend/scripts/run_e2e.py, after seeded.spec.ts.
//
// These test the session layer directly: the web client's own session code is loaded into the
// page from the development server. "Another tab" signs in with plain fetch, so nothing tells this one.
//
// Nothing secret is put into an assertion or a log: only statuses, ids and yes/no answers.

const ADMIN = process.env.E2E_ADMIN_EMAIL!
const AINA = 'aina.demo@example.com'
const BEN = 'ben.demo@example.com'
const CHITRA = 'chitra.demo@example.com' // her password is changed by S3 and stays changed
const demoPassword = () => process.env.E2E_DEMO_PASSWORD!

interface Session {
  user: { id: number; full_name: string }
  csrf_token: string
  session_ref: string
}

/** What the loaded client said: an answer, or the kind of refusal. */
interface Said {
  ok?: { items: { requester: { id: number } }[]; total: number }
  error?: string
  code?: string
}

interface Client {
  state: () => { status: string; userId?: number; check?: string; epoch?: number }
  refresh: () => Promise<void>
  signIn: (email: string, password: string) => Promise<Said>
  signOut: () => Promise<Said>
  tickets: () => Promise<Said>
}

type WithClient = Window & { client?: Client; pending?: Promise<Said> }

// --- another tab: plain requests, which announce nothing ---

async function send(page: Page, method: string, path: string, headers = {}, body?: unknown) {
  return page.evaluate(
    async ([method, path, headers, body]) => {
      const response = await fetch(path, {
        method,
        headers: body ? { 'content-type': 'application/json', ...headers } : headers,
        body: body ?? undefined,
      })
      const text = await response.text()
      return { status: response.status, body: text ? JSON.parse(text) : null }
    },
    [method, path, headers, body === undefined ? null : JSON.stringify(body)] as const,
  )
}

async function signIn(page: Page, email: string, password = demoPassword()): Promise<Session> {
  const answer = await send(page, 'POST', '/api/v1/auth/login', {}, { email, password })
  expect(answer.status).toBe(200)
  return answer.body as Session
}

const me = (page: Page) => send(page, 'GET', '/api/v1/auth/me')
const readTickets = (page: Page, ref: string) =>
  send(page, 'GET', '/api/v1/tickets?page_size=100', { 'x-session-ref': ref })

const requesters = (items: { requester: { id: number } }[]) => [
  ...new Set(items.map((ticket) => ticket.requester.id)),
]

// --- this tab: the web client's own session store ---

async function loadClient(page: Page): Promise<void> {
  await page.addScriptTag({
    type: 'module',
    content: `
      import { SessionStore } from '/src/session/store.ts'
      import { createSend } from '/src/api/client.ts'
      import * as api from '/src/api/operations.ts'
      const store = new SessionStore(createSend())
      const said = (promise) => promise.then(
        (ok) => ({ ok: ok ?? undefined }),
        (error) => ({ error: error.name, code: error.code }),
      )
      window.client = {
        state: () => {
          const s = store.getState()
          return { status: s.status, userId: s.user?.id, check: s.check, epoch: s.epoch }
        },
        refresh: () => store.refresh(),
        signIn: (email, password) => said(store.signIn({ email, password })),
        signOut: () => said(store.signOut()),
        tickets: () => said(store.call(api.listTickets({ page_size: 100 }))),
      }
    `,
  })
  await page.waitForFunction(() => 'client' in window)
}

const state = (page: Page) => page.evaluate(() => (window as WithClient).client!.state())
const refresh = (page: Page) => page.evaluate(() => (window as WithClient).client!.refresh())
const tickets = (page: Page) => page.evaluate(() => (window as WithClient).client!.tickets())
const clientSignIn = (page: Page, email: string) =>
  page.evaluate(
    ([email, password]) => (window as WithClient).client!.signIn(email, password),
    [email, demoPassword()] as const,
  )

async function twoTabs(context: BrowserContext): Promise<[Page, Page]> {
  const a = await context.newPage()
  const b = await context.newPage()
  await a.goto('/')
  await b.goto('/')
  return [a, b]
}

/**
 * The application itself, signed in as whoever the cookie holds, with its dashboard read.
 * A read still on its way when the session is replaced is answered 401, and the tab then says
 * its session ended until it is shown again.
 */
async function showApp(page: Page, name: string): Promise<void> {
  await page.reload()
  await expect(page.getByText(name, { exact: true })).toBeVisible()
  await expect(page.getByText('in total')).toBeVisible()
}

/** Let the server answer the next request for `path`, and keep the answer from the page. */
async function hold(page: Page, path: string) {
  let release = () => {}
  let answered = () => {}
  const gate = new Promise<void>((resolve) => (release = resolve))
  const seen = new Promise<void>((resolve) => (answered = resolve))
  await page.route(
    (url) => url.pathname === path,
    async (route) => {
      const response = await route.fetch()
      answered()
      await gate
      await route.fulfill({ response })
    },
    { times: 1 },
  )
  return { seen, release: () => release() }
}

test('the seeded set has seven accounts, one of them inactive', async ({ page }) => {
  await page.goto('/')
  const admin = await signIn(page, ADMIN, process.env.E2E_ADMIN_PASSWORD!)
  const list = await send(page, 'GET', '/api/v1/users?page_size=100', {
    'x-session-ref': admin.session_ref,
  })
  expect(list.status).toBe(200)
  expect(list.body.total).toBe(7)
  expect(list.body.items.filter((u: { is_active: boolean }) => !u.is_active)).toHaveLength(1)
})

test('S1: another account signs in behind a tab', async ({ context }) => {
  const [a, b] = await twoTabs(context)
  const aina = await signIn(a, AINA)
  await showApp(a, 'Aina Demo')
  await loadClient(a)
  await refresh(a)
  expect(requesters((await tickets(a)).ok!.items)).toEqual([aina.user.id])

  const ben = await signIn(b, BEN)
  const old = await readTickets(a, aina.session_ref)
  expect([old.status, old.body.error.code]).toEqual([409, 'SESSION_MISMATCH'])

  // The client: refused, nothing of the new account under the old one, then shown as itself.
  const refused = await tickets(a)
  expect(refused.ok).toBeUndefined()
  expect(refused.error).toBe('StaleError')
  expect((await state(a)).userId).toBe(ben.user.id)

  // The application's own button must not sign the other account out.
  await a.getByRole('button', { name: 'Sign out' }).click()
  await expect(a.getByText('Ben Demo', { exact: true })).toBeVisible()
  await expect(a.getByText('Aina Demo')).toHaveCount(0)
  expect((await me(b)).body.user.id).toBe(ben.user.id)
})

test('S2: the same account signs in again behind a tab', async ({ context }) => {
  const [a, b] = await twoTabs(context)
  const first = await signIn(a, AINA)
  await showApp(a, 'Aina Demo')
  await loadClient(a)
  await refresh(a)
  const before = await state(a)

  const second = await signIn(b, AINA)
  expect(second.session_ref === first.session_ref).toBe(false)
  expect((await readTickets(a, first.session_ref)).status).toBe(409)

  const refused = await tickets(a)
  expect(refused.code).toBe('SESSION_MISMATCH')
  const after = await state(a)
  expect([after.status, after.userId, after.check]).toEqual(['ready', first.user.id, 'confirmed'])
  expect(after.epoch).toBe(before.epoch! + 1)
  expect((await tickets(a)).ok!.total).toBe(8) // asked for again: the new session is named

  await a.getByRole('button', { name: 'Sign out' }).click()
  await expect(a.getByRole('alert')).toHaveText(
    'You are still signed in. Your session changed, so nothing was done. Try again.',
  )
  expect((await me(b)).status).toBe(200)
})

test('S3: the password is changed in one tab while another reads', async ({ context }) => {
  const [a, b] = await twoTabs(context)
  const chitra = await signIn(a, CHITRA)
  await loadClient(a)
  await refresh(a)
  const before = await state(a)
  const oldCookie = await context.cookies()

  const current = (await me(b)).body as Session
  const changed = await send(
    b,
    'POST',
    '/api/v1/auth/change-password',
    { 'x-csrf-token': current.csrf_token, 'x-session-ref': current.session_ref },
    { current_password: demoPassword(), new_password: randomBytes(18).toString('base64url') },
  )
  expect(changed.status).toBe(200)

  expect((await readTickets(a, chitra.session_ref)).status).toBe(409)
  expect((await tickets(a)).code).toBe('SESSION_MISMATCH')
  expect((await state(a)).epoch).toBe(before.epoch! + 1)
  expect(requesters((await tickets(a)).ok!.items)).toEqual([chitra.user.id])

  // The cookie from before the change no longer opens anything.
  await context.clearCookies()
  await context.addCookies(oldCookie)
  expect((await readTickets(a, chitra.session_ref)).status).toBe(401)
})

test('S4: an answer held in the browser past a sign-out and another sign-in', async ({ context }) => {
  const [a, b] = await twoTabs(context)
  const aina = await signIn(a, AINA)
  await loadClient(a)
  await refresh(a)

  const held = await hold(a, '/api/v1/tickets')
  await a.evaluate(() => {
    const view = window as WithClient
    view.pending = view.client!.tickets()
  })
  await held.seen // the server has answered for Aina; the page has not seen it

  const out = await send(b, 'POST', '/api/v1/auth/logout', {
    'x-csrf-token': aina.csrf_token,
    'x-session-ref': aina.session_ref,
  })
  expect(out.status).toBe(204)
  const ben = await signIn(b, BEN)
  await refresh(a) // as when the tab is shown again
  held.release()

  const late = await a.evaluate(() => (window as WithClient).pending!)
  expect(late.ok).toBeUndefined()
  expect(late.error).toBe('StaleError')
  expect((await state(a)).userId).toBe(ben.user.id)
})

test('S5: a sign-out answer arrives after a newer sign-in', async ({ context }) => {
  const [a, b] = await twoTabs(context)
  await signIn(a, AINA)
  await loadClient(a)
  await refresh(a)

  const held = await hold(a, '/api/v1/auth/logout')
  await a.evaluate(() => {
    const view = window as WithClient
    view.pending = view.client!.signOut()
  })
  await held.seen
  const ben = await signIn(b, BEN)
  held.release() // its "remove the cookie" reaches the browser after Ben's cookie
  expect((await a.evaluate(() => (window as WithClient).pending!)).error).toBeUndefined()
  expect((await state(a)).status).toBe('signed-out')

  // Either outcome is acceptable; another account's data is not. Record which one happened.
  const read = await readTickets(b, ben.session_ref)
  expect([200, 401]).toContain(read.status)
  if (read.status === 200) expect(requesters(read.body.items)).toEqual([ben.user.id])
  const observed =
    read.status === 401 ? 'the late answer removed the newer cookie' : 'the newer cookie survived'
  test.info().annotations.push({ type: 'S5', description: observed })
  console.log(`S5 observed: ${observed}`)

  await refresh(a)
  expect((await state(a)).status).toBe(read.status === 401 ? 'signed-out' : 'ready')
})

test('S6: two tabs sign in at the same time', async ({ context }) => {
  const [a, b] = await twoTabs(context)
  await loadClient(a)
  await loadClient(b)
  await refresh(a)
  await refresh(b)

  const [first, second] = await Promise.all([clientSignIn(a, AINA), clientSignIn(b, BEN)])
  expect([first.error, second.error]).toEqual([undefined, undefined])
  const own = [(await state(a)).userId!, (await state(b)).userId!]
  expect(own[0] === own[1]).toBe(false)

  const answers = [await tickets(a), await tickets(b)]
  const worked = answers.map((answer) => answer.ok !== undefined)
  expect(worked.filter(Boolean)).toHaveLength(1) // the one whose cookie was kept
  const winner = worked.indexOf(true)
  expect(requesters(answers[winner].ok!.items)).toEqual([own[winner]])

  // The other tab was refused, got nothing, and now shows the account the cookie holds.
  const loser = [a, b][1 - winner]
  expect(answers[1 - winner].error).toBe('StaleError')
  expect((await state(loser)).userId).toBe(own[winner])
})
