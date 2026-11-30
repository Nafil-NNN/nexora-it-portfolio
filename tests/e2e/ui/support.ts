// A stand-in for the API, in the browser. Every request under /api is answered here, so these
// tests need no database. A request that was not expected is refused and fails the test.

import { expect, test as base, type Page, type Route } from '@playwright/test'

export type Role = 'employee' | 'it_support' | 'admin'
type Answer = { status: number; body?: unknown; headers?: Record<string, string> } | 'network'

export const account = (id = 1, role: Role = 'employee', temporary = false) => ({
  user: {
    id,
    email: `user${id}@example.com`,
    full_name: `Synthetic User ${id}`,
    role,
    must_change_password: temporary,
  },
  csrf_token: `synthetic-csrf-${id}`,
  session_ref: reference(`${id}`),
})

/** A made-up value with the form of a session reference. */
export const reference = (name: string) => `syntheticRef-${name}`.padEnd(43, '_')

export const refusal = (status: number, code: string): Answer => ({
  status,
  body: { error: { code, message: `Synthetic ${code}`, details: [] } },
})
export const signedOut = refusal(401, 'UNAUTHENTICATED')
export const ok = (body: unknown): Answer => ({ status: 200, body })

export const aTicket = (id = 7, status = 'open') => ({
  id,
  title: 'Synthetic printer fault',
  description: 'A made-up description for the stand-in.',
  priority: 'medium',
  status,
  requester: { id: 90, full_name: 'Request Person' },
  assignee: { id: 91, full_name: 'Support Person' },
  version: 1,
  created_at: '2026-11-30T01:00:00Z',
  updated_at: '2026-11-30T02:00:00Z',
  resolved_at: null,
  closed_at: null,
})

export const anAccount = (id = 3, role: Role = 'it_support', active = true) => ({
  id,
  email: `person${id}@example.com`,
  full_name: `Listed Person ${id}`,
  role,
  is_active: active,
  must_change_password: false,
})

export const pageOf = <Item>(...items: Item[]) => ({ items, page: 1, page_size: 20, total: items.length })

/** What the screens read, unless a test says otherwise. */
const DATA: Record<string, unknown> = {
  'GET /dashboard': { by_status: { open: 3, in_progress: 2, resolved: 1, closed: 4 }, total: 10, unassigned: 1 },
  'GET /tickets': pageOf(aTicket()),
  'GET /tickets/7': aTicket(),
  'GET /users': pageOf(anAccount()),
  'GET /users/3': anAccount(),
}

export interface Call {
  key: string
  headers: Record<string, string>
}

export class Api {
  calls: Call[] = []
  unexpected: string[] = []
  private answers = new Map<string, () => Answer | Promise<Answer>>(
    Object.entries(DATA).map(([key, body]) => [key, () => ok(body)]),
  )

  on(key: string, answer: Answer | (() => Answer)): void {
    this.answers.set(key, typeof answer === 'function' ? answer : () => answer)
  }

  /** Keep requests for `key` unanswered until the returned function gives the answer. */
  hold(key: string): (answer: Answer) => void {
    let release: (answer: Answer) => void = () => {}
    const held = new Promise<Answer>((resolve) => (release = resolve))
    this.answers.set(key, () => held)
    return release
  }

  me(answer: Answer | ReturnType<typeof account>): void {
    this.on('GET /auth/me', typeof answer === 'object' && 'user' in answer ? ok(answer) : (answer as Answer))
  }

  count(key: string): number {
    return this.calls.filter((call) => call.key === key).length
  }

  async handle(route: Route): Promise<void> {
    const request = route.request()
    const path = new URL(request.url()).pathname.replace('/api/v1', '')
    const key = `${request.method()} ${path}`
    this.calls.push({ key, headers: request.headers() })
    const answer = await this.answers.get(key)?.()
    if (!answer) {
      this.unexpected.push(key)
      return route.abort()
    }
    if (answer === 'network') return route.abort('connectionfailed')
    return route.fulfill({
      status: answer.status,
      headers: { 'content-type': 'application/json', ...answer.headers },
      body: answer.body === undefined ? '' : JSON.stringify(answer.body),
    })
  }
}

export const test = base.extend<{ api: Api; pageErrors: string[] }>({
  api: [
    async ({ context }, use) => {
      const api = new Api()
      // By path: '/src/api/...' is the application's own source, served by the same server.
      await context.route(
        (url) => url.pathname.startsWith('/api/'),
        (route) => api.handle(route),
      )
      await use(api)
      expect(api.unexpected, 'requests nobody expected').toEqual([])
    },
    { auto: true },
  ],
  // Errors thrown by the application. Failed requests that a test provokes are not errors of it.
  pageErrors: [
    async ({ context }, use) => {
      const errors: string[] = []
      context.on('weberror', (error) => errors.push(error.error().message))
      context.on('console', (message) => {
        if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) {
          errors.push(message.text())
        }
      })
      await use(errors)
      expect(errors, 'errors in the page').toEqual([])
    },
    { auto: true },
  ],
})

export { expect }

export const heading = (page: Page, name: string) => page.getByRole('heading', { level: 1, name })

/** What a tab does when it is shown again: it asks who is signed in. */
export const revisit = (page: Page) =>
  page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')))

/** What another tab does after signing in or out: it tells the others to look again. */
export const notify = (page: Page) =>
  page.evaluate(() => {
    const channel = new BroadcastChannel('nexora-session')
    channel.postMessage('changed')
    channel.close()
  })

export const stored = (page: Page) =>
  page.evaluate(async () => ({
    local: Object.keys(localStorage),
    session: Object.keys(sessionStorage),
    databases: (await indexedDB.databases()).map((db) => db.name),
    cookie: document.cookie,
  }))
