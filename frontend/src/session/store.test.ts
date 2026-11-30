// The session against a scripted API: every request is held until the test answers it, so the
// order in which answers arrive is under the test's control.

import { describe, expect, it } from 'vitest'
import type { Send, SendOptions } from '../api/client.ts'
import { ApiError } from '../api/errors.ts'
import * as api from '../api/operations.ts'
import type { Role, SignedIn } from '../api/types.ts'
import { StaleError } from './stale.ts'
import { BusyError, SessionStore, type TabChannel } from './store.ts'

interface Pending {
  name: string
  csrf: string | undefined
  ref: string | undefined
  answer: (value: unknown) => void
  fail: (error: unknown) => void
}

function scripted() {
  const sent: string[] = []
  const waiting: Pending[] = []
  const send: Send = <Result>(operation: api.Operation<Result>, options: SendOptions = {}) => {
    const name = `${operation.method} ${operation.path.replace('/api/v1', '')}`
    sent.push(options.csrfToken ? `${name} [${options.csrfToken}]` : name)
    return new Promise<Result>((resolve, reject) => {
      waiting.push({ name, csrf: options.csrfToken, ref: options.sessionRef, answer: resolve as (value: unknown) => void, fail: reject })
    })
  }
  const next = async (name: string): Promise<Pending> => {
    for (let turn = 0; turn < 50; turn++) {
      const index = waiting.findIndex((request) => request.name === name)
      if (index >= 0) return waiting.splice(index, 1)[0]
      await Promise.resolve()
    }
    throw new Error(`no request for ${name}; sent: ${sent.join(', ')}`)
  }
  return { send, sent, waiting, next }
}

const account = (id = 1, role: Role = 'employee', temporary = false, token = `csrf-${id}`): SignedIn => ({
  user: { id, email: `user${id}@example.com`, full_name: `User ${id}`, role, must_change_password: temporary },
  csrf_token: token,
  session_ref: `ref-of-${token}`,
})

const refusal = (status: number, code: string, uncertain = false) =>
  new ApiError({ status, code, message: code, uncertain })
const unauthenticated = () => refusal(401, 'UNAUTHENTICATED')
const csrfFailed = () => refusal(403, 'CSRF_FAILED')
const network = (uncertain: boolean) => new ApiError({ code: 'NETWORK', message: 'x', uncertain })

function channel() {
  let listener = () => {}
  const state = { announced: 0 }
  const tab: TabChannel = {
    announce: () => void state.announced++,
    listen: (onChange) => {
      listener = onChange
      return () => (listener = () => {})
    },
  }
  return { tab, state, notify: () => listener() }
}

async function signedIn(first = account()) {
  const server = scripted()
  const tabs = channel()
  const store = new SessionStore(server.send)
  store.connect(tabs.tab)
  const started = store.refresh()
  ;(await server.next('GET /auth/me')).answer(first)
  await started
  server.sent.length = 0
  return { store, server, tabs }
}

const change = () => api.changeStatus(5, { status: 'closed', version: 1 })
const CHANGE = 'POST /tickets/5/status'
const state = (store: SessionStore) => {
  const current = store.getState()
  if (current.status === 'loading' || current.status === 'unreachable') return current.status
  const check = current.check === 'confirmed' ? '' : `:${current.check}`
  if (current.status === 'signed-out') return `signed-out:${current.reason}${check}`
  return `${current.status}:${current.user.id}${check}`
}
const settle = () => new Promise((resolve) => setTimeout(resolve, 0))
/** The promise's outcome, observed at once so that a rejection is never unhandled. */
const outcome = (promise: Promise<unknown>) => promise.then((value) => value ?? 'done', (error: unknown) => error)

const credentials = { email: 'user1@example.com', password: 'synthetic' }

async function visitor() {
  const server = scripted()
  const tabs = channel()
  const store = new SessionStore(server.send)
  store.connect(tabs.tab)
  const started = store.refresh()
  ;(await server.next('GET /auth/me')).fail(unauthenticated())
  await started
  server.sent.length = 0
  return { store, server, tabs }
}

describe('starting', () => {
  it.each([
    ['signed in', account(), 'ready:1'],
    ['with a temporary password', account(1, 'employee', true), 'must-change-password:1'],
  ])('finds the account %s', async (_name, answer, expected) => {
    const { store } = await signedIn(answer)
    expect(state(store)).toBe(expected)
  })

  it.each([
    [unauthenticated(), 'signed-out:none'],
    [network(false), 'unreachable'],
    [refusal(500, 'INTERNAL_ERROR'), 'unreachable'],
  ])('does not call a failure to check "signed out" (%o)', async (error, expected) => {
    const server = scripted()
    const store = new SessionStore(server.send)
    const started = store.refresh()
    ;(await server.next('GET /auth/me')).fail(error)
    await started
    expect(state(store)).toBe(expected)
  })

  it('can retry after being unreachable', async () => {
    const server = scripted()
    const store = new SessionStore(server.send)
    const first = store.refresh()
    ;(await server.next('GET /auth/me')).fail(network(false))
    await first
    const second = store.retry()
    expect(state(store)).toBe('loading')
    ;(await server.next('GET /auth/me')).answer(account())
    await second
    expect(state(store)).toBe('ready:1')
  })

  it('fences the account when a later check merely fails, until one succeeds', async () => {
    const { store, server } = await signedIn()
    const again = store.revisit()
    expect(state(store)).toBe('ready:1:checking')
    ;(await server.next('GET /auth/me')).fail(network(false))
    await again
    expect(state(store)).toBe('ready:1:failed')
    server.sent.length = 0
    expect(await outcome(store.call(api.getDashboard()))).toBeInstanceOf(BusyError)
    expect(await outcome(store.signOut())).toBeInstanceOf(BusyError)
    expect(await outcome(store.changePassword({ current_password: 'a', new_password: 'b' }))).toBeInstanceOf(BusyError)
    expect(server.sent).toEqual([])
    const retried = store.retry()
    ;(await server.next('GET /auth/me')).answer(account())
    await retried
    expect(state(store)).toBe('ready:1')
  })

  it('says the session ended when a later check finds none', async () => {
    const { store, server } = await signedIn()
    const again = store.revisit()
    ;(await server.next('GET /auth/me')).fail(unauthenticated())
    await again
    expect(state(store)).toBe('signed-out:ended')
  })
})

describe('answers that arrive too late', () => {
  async function switchAccount(server: ReturnType<typeof scripted>, store: SessionStore) {
    const switched = store.changedElsewhere()
    ;(await server.next('GET /auth/me')).answer(account(2))
    await switched
  }

  it.each(['answer', 'refusal'])('drops a read %s that belongs to the previous account', async (kind) => {
    const { store, server } = await signedIn()
    const read = outcome(store.call(api.getDashboard()))
    const pending = await server.next('GET /dashboard')
    await switchAccount(server, store)
    if (kind === 'answer') pending.answer({ total: 99 })
    else pending.fail(unauthenticated())
    expect(await read).toBeInstanceOf(StaleError)
    expect(state(store)).toBe('ready:2') // an old refusal does not sign the new account out
  })

  it('says that a change answered too late may have been saved', async () => {
    const { store, server } = await signedIn()
    const saved = outcome(store.call(change()))
    const pending = await server.next(CHANGE)
    await switchAccount(server, store)
    pending.answer({})
    expect(await saved).toMatchObject({ name: 'StaleError', changeMayBeSaved: true })
    expect(server.waiting).toEqual([])
  })

  it('does not let a slow check bring back a signed-out account', async () => {
    const { store, server } = await signedIn()
    const first = store.refresh()
    const slow = await server.next('GET /auth/me')
    server.sent.length = 0
    expect(await outcome(store.signOut())).toBeInstanceOf(BusyError) // not while it is in doubt
    expect(server.sent).toEqual([])
    const second = store.refresh()
    ;(await server.next('GET /auth/me')).answer(account())
    await second
    const leaving = store.signOut()
    ;(await server.next('POST /auth/logout')).answer(undefined)
    await leaving
    slow.answer(account())
    await first
    expect(state(store)).toBe('signed-out:signed-out')
  })

  it('treats a changed role as a different view of the data', async () => {
    const { store, server } = await signedIn(account(1, 'admin'))
    const read = outcome(store.call(api.listAccounts()))
    const pending = await server.next('GET /users')
    const check = store.refresh()
    ;(await server.next('GET /auth/me')).answer(account(1, 'employee'))
    await check
    pending.answer({ items: [] })
    expect(await read).toBeInstanceOf(StaleError)
  })

  it.each(['answer', 'refusal'])('drops a read %s that was sent before a check of the same account', async (kind) => {
    const { store, server } = await signedIn()
    const read = outcome(store.call(api.getDashboard()))
    const pending = await server.next('GET /dashboard')
    const check = store.revisit()
    ;(await server.next('GET /auth/me')).answer(account())
    await check
    if (kind === 'answer') pending.answer({ total: 3 })
    else pending.fail(unauthenticated())
    expect(await read).toBeInstanceOf(StaleError)
    expect(state(store)).toBe('ready:1')
  })

  it('shows nothing old when another tab changed something and the check fails', async () => {
    const { store, server, tabs } = await signedIn()
    tabs.notify()
    expect(state(store)).toBe('ready:1:checking') // fenced before the answer
    ;(await server.next('GET /auth/me')).fail(network(false))
    await settle()
    expect(state(store)).toBe('ready:1:failed')
    expect(tabs.state.announced).toBe(0) // being told is not told on
  })

  it('refuses requests when nobody is signed in', async () => {
    const server = scripted()
    const store = new SessionStore(server.send)
    expect(await outcome(store.call(api.getDashboard()))).toBeInstanceOf(StaleError)
    expect(server.sent).toEqual([])
  })
})

describe('what the API refuses', () => {
  it('ends the session on UNAUTHENTICATED, not on any other 401', async () => {
    const { store, server } = await signedIn()
    const wrong = outcome(store.changePassword({ current_password: 'a', new_password: 'b' }))
    ;(await server.next('POST /auth/change-password')).fail(refusal(401, 'INVALID_CREDENTIALS'))
    expect(await wrong).toMatchObject({ code: 'INVALID_CREDENTIALS' })
    expect(state(store)).toBe('ready:1')

    const read = outcome(store.call(api.getDashboard()))
    ;(await server.next('GET /dashboard')).fail(unauthenticated())
    expect(await read).toMatchObject({ code: 'UNAUTHENTICATED' })
    expect(state(store)).toBe('signed-out:ended')
  })

  it.each([
    ['another status', refusal(500, 'UNAUTHENTICATED', true)],
    ['an uncertain answer', refusal(401, 'UNAUTHENTICATED', true)],
  ])('does not sign out for the code with %s', async (_name, error) => {
    const { store, server } = await signedIn()
    const read = outcome(store.call(api.getDashboard()))
    ;(await server.next('GET /dashboard')).fail(error)
    expect(await read).toBe(error)
    expect(state(store)).toBe('ready:1')
  })

  it('looks again when told that the password must be changed', async () => {
    const { store, server } = await signedIn()
    const read = outcome(store.call(api.getDashboard()))
    ;(await server.next('GET /dashboard')).fail(refusal(403, 'PASSWORD_CHANGE_REQUIRED'))
    ;(await server.next('GET /auth/me')).answer(account(1, 'employee', true))
    expect(await read).toMatchObject({ code: 'PASSWORD_CHANGE_REQUIRED' })
    expect(state(store)).toBe('must-change-password:1')
  })

  it.each([
    ['a network failure', network(true)],
    ['a server failure', refusal(500, 'INTERNAL_ERROR', true)],
    ['a version conflict', refusal(409, 'VERSION_CONFLICT')],
    ['a busy answer', refusal(409, 'CONCURRENT_UPDATE')],
    ['a limit', refusal(429, 'RATE_LIMITED')],
  ])('never sends a change again after %s', async (_name, error) => {
    const { store, server } = await signedIn()
    const saved = outcome(store.call(change()))
    ;(await server.next(CHANGE)).fail(error)
    expect(await saved).toBe(error)
    expect(server.sent).toEqual([`${CHANGE} [csrf-1]`])
  })
})

describe('CSRF_FAILED: nothing is sent again', () => {
  async function refused() {
    const session = await signedIn()
    const saved = outcome(session.store.call(change()))
    ;(await session.server.next(CHANGE)).fail(csrfFailed())
    const check = await session.server.next('GET /auth/me')
    return { ...session, saved, check }
  }

  const onlyTheFirst = [`${CHANGE} [csrf-1]`, 'GET /auth/me']

  it.each([
    ['the same account with a new session', account(1, 'employee', false, 'csrf-new')],
    ['the same account with the same token', account()],
  ])('reports the refusal for %s and leaves it to the user', async (_name, answer) => {
    const { store, server, saved, check } = await refused()
    expect(state(store)).toBe('ready:1:checking')
    check.answer(answer)
    expect(await saved).toMatchObject({ code: 'CSRF_FAILED', uncertain: false })
    await settle()
    expect(state(store)).toBe('ready:1')
    expect(server.sent).toEqual(onlyTheFirst)
    expect(server.waiting).toEqual([])
  })

  it('uses the new token when the user asks again', async () => {
    const { store, server, saved, check } = await refused()
    check.answer(account(1, 'employee', false, 'csrf-new'))
    await saved
    const again = outcome(store.call(change()))
    ;(await server.next(CHANGE)).answer({ id: 5 })
    expect(await again).toEqual({ id: 5 })
    expect(server.sent.at(-1)).toBe(`${CHANGE} [csrf-new]`)
  })

  it.each([
    ['a server error', refusal(500, 'CSRF_FAILED', true)],
    ['another status', refusal(409, 'CSRF_FAILED')],
    ['an uncertain answer', refusal(403, 'CSRF_FAILED', true)],
  ])('does not even check for the code with %s', async (_name, error) => {
    const { store, server } = await signedIn()
    const saved = outcome(store.call(change()))
    ;(await server.next(CHANGE)).fail(error)
    expect(await saved).toBe(error)
    expect(server.sent).toEqual([`${CHANGE} [csrf-1]`])
  })

  it.each([
    ['another account', account(2)],
    ['another role', account(1, 'admin')],
    ['a temporary password', account(1, 'employee', true)],
  ])('drops the refusal when the check finds %s', async (_name, other) => {
    const { server, saved, check } = await refused()
    check.answer(other)
    expect(await saved).toMatchObject({ name: 'StaleError', changeMayBeSaved: false })
    expect(server.sent).toEqual(onlyTheFirst)
  })

  it.each([
    ['there is no session', unauthenticated(), 'UNAUTHENTICATED', 'signed-out:ended'],
    ['the check fails', network(false), 'CSRF_FAILED', 'ready:1:failed'],
  ])('reports it when %s', async (_name, error, code, expected) => {
    const { store, server, saved, check } = await refused()
    check.fail(error)
    expect(await saved).toMatchObject({ code })
    expect(state(store)).toBe(expected)
    expect(server.sent).toEqual(onlyTheFirst)
  })

  it('sends neither of two refused changes again', async () => {
    const { store, server } = await signedIn()
    const first = outcome(store.call(change()))
    const one = await server.next(CHANGE)
    const second = outcome(store.call(change()))
    const two = await server.next(CHANGE)
    one.fail(csrfFailed())
    const check = await server.next('GET /auth/me')
    two.fail(csrfFailed())
    expect(await second).toBeInstanceOf(StaleError)
    check.answer(account(1, 'employee', false, 'csrf-new'))
    expect(await first).toMatchObject({ code: 'CSRF_FAILED' })
    expect(server.sent).toEqual([`${CHANGE} [csrf-1]`, `${CHANGE} [csrf-1]`, 'GET /auth/me'])
  })

  it.each([
    ['signOut', 'POST /auth/logout'],
    ['changePassword', 'POST /auth/change-password'],
  ] as const)('does not send %s again for the same account with a new session', async (action, path) => {
    const { store, server, tabs } = await signedIn()
    const run = () =>
      action === 'signOut' ? store.signOut() : store.changePassword({ current_password: 'a', new_password: 'b' })
    const done = outcome(run())
    ;(await server.next(path)).fail(csrfFailed())
    const check = await server.next('GET /auth/me')
    expect(state(store)).toBe('ready:1:changing')
    check.answer(account(1, 'employee', false, 'csrf-new'))
    expect(await done).toMatchObject({ code: 'CSRF_FAILED' })
    await settle()
    expect(state(store)).toBe('ready:1')
    expect(server.sent).toEqual([`${path} [csrf-1]`, 'GET /auth/me'])
    expect(server.waiting).toEqual([])
    expect(tabs.state.announced).toBe(0) // this tab changed nothing
    // Asked again by the user, it goes with the new token.
    void outcome(run())
    await server.next(path)
    expect(server.sent.at(-1)).toBe(`${path} [csrf-new]`)
  })

  it.each([
    ['during the refused request', 'request'],
    ['during the check after it', 'check'],
  ])('keeps a notification that arrives %s, and still sends nothing again', async (_name, when) => {
    const { store, server, tabs } = await signedIn()
    const leaving = outcome(store.signOut())
    const logout = await server.next('POST /auth/logout')
    if (when === 'request') tabs.notify()
    logout.fail(csrfFailed())
    const check = await server.next('GET /auth/me')
    if (when === 'check') tabs.notify()
    expect(state(store)).toBe('ready:1:changing')
    check.answer(account(1, 'employee', false, 'csrf-new'))
    expect(await leaving).toMatchObject({ code: 'CSRF_FAILED' })
    expect(state(store)).toBe('ready:1:checking') // the notification is looked at now
    ;(await server.next('GET /auth/me')).answer(account(1, 'employee', false, 'csrf-newer'))
    await settle()
    expect(state(store)).toBe('ready:1')
    expect(server.sent).toEqual(['POST /auth/logout [csrf-1]', 'GET /auth/me', 'GET /auth/me'])
  })

  it('counts a sign-out as done when the check after the refusal finds no session', async () => {
    const { store, server } = await signedIn()
    const leaving = outcome(store.signOut())
    ;(await server.next('POST /auth/logout')).fail(csrfFailed())
    ;(await server.next('GET /auth/me')).fail(unauthenticated())
    expect(await leaving).toBe('done')
    expect(state(store)).toBe('signed-out:signed-out')
    expect(server.sent).toEqual(['POST /auth/logout [csrf-1]', 'GET /auth/me'])
  })
})

describe('signing in, out and changing the password', () => {
  it('signs in once and tells the other tabs', async () => {
    const { store, server, tabs } = await visitor()
    const first = store.signIn({ email: 'user1@example.com', password: 'synthetic' })
    expect(state(store)).toBe('signed-out:none:changing')
    await expect(store.signIn({ email: 'user2@example.com', password: 'synthetic' })).rejects.toThrow(BusyError)
    ;(await server.next('POST /auth/login')).answer(account())
    await first
    expect(state(store)).toBe('ready:1')
    expect(tabs.state.announced).toBe(1)
    expect(server.sent).toEqual(['POST /auth/login']) // no token before there is a session
  })

  it.each([
    ['no session', (r: Pending) => r.fail(unauthenticated()), 'signed-out:none'],
    ['a session of that account', (r: Pending) => r.answer(account()), 'ready:1'],
    ['a session of another account', (r: Pending) => r.answer(account(2)), 'ready:2'],
    ['nothing, because it fails too', (r: Pending) => r.fail(network(false)), 'signed-out:none:failed'],
  ])('checks after a sign-in without an answer and finds %s', async (_name, respond, expected) => {
    const { store, server, tabs } = await visitor()
    const attempt = outcome(store.signIn(credentials))
    ;(await server.next('POST /auth/login')).fail(network(true))
    const check = await server.next('GET /auth/me')
    expect(state(store)).toBe('signed-out:none:changing') // fenced until it has answered
    respond(check)
    expect(await attempt).toMatchObject({ uncertain: true }) // never reported as done or not done
    expect(state(store)).toBe(expected)
    expect(server.sent).toEqual(['POST /auth/login', 'GET /auth/me']) // sign-in not sent again
    expect(tabs.state.announced).toBe(1) // the cookie may have changed
  })

  it('does not check after a sign-in that was clearly refused', async () => {
    const { store, server, tabs } = await visitor()
    const attempt = outcome(store.signIn({ email: 'user1@example.com', password: 'synthetic' }))
    ;(await server.next('POST /auth/login')).fail(refusal(401, 'INVALID_CREDENTIALS'))
    expect(await attempt).toMatchObject({ code: 'INVALID_CREDENTIALS' })
    expect([state(store), server.sent.length, tabs.state.announced]).toEqual(['signed-out:none', 1, 0])
  })

  it.each([
    ['204', (request: Pending) => request.answer(undefined)],
    ['401', (request: Pending) => request.fail(unauthenticated())],
  ])('is signed out after %s', async (_name, respond) => {
    const { store, server, tabs } = await signedIn()
    const leaving = store.signOut()
    respond(await server.next('POST /auth/logout'))
    await leaving
    expect(state(store)).toBe('signed-out:signed-out')
    expect(tabs.state.announced).toBe(1)
  })

  it('stays signed in when the service is busy', async () => {
    const { store, server, tabs } = await signedIn()
    const busy = refusal(409, 'CONCURRENT_UPDATE')
    const leaving = outcome(store.signOut())
    ;(await server.next('POST /auth/logout')).fail(busy)
    expect(await leaving).toBe(busy)
    expect(state(store)).toBe('ready:1')
    expect([server.sent.length, tabs.state.announced]).toEqual([1, 0])
    // And the user can try again by hand.
    const again = store.signOut()
    ;(await server.next('POST /auth/logout')).answer(undefined)
    await again
    expect(state(store)).toBe('signed-out:signed-out')
  })

  async function unclearSignOut() {
    const session = await signedIn()
    const leaving = outcome(session.store.signOut())
    ;(await session.server.next('POST /auth/logout')).fail(network(true))
    const check = await session.server.next('GET /auth/me')
    return { ...session, leaving, check }
  }

  it('checks after a sign-out without an answer: a session is found', async () => {
    const { store, server, tabs, leaving, check } = await unclearSignOut()
    expect(state(store)).toBe('ready:1:changing') // fenced until the check has answered
    check.answer(account())
    expect(await leaving).toMatchObject({ uncertain: true })
    expect(state(store)).toBe('ready:1')
    expect(server.sent).toEqual(['POST /auth/logout [csrf-1]', 'GET /auth/me'])
    expect(tabs.state.announced).toBe(1)
  })

  it('checks after a sign-out without an answer: another account is found', async () => {
    const { store, server, leaving, check } = await unclearSignOut()
    check.answer(account(2))
    expect(await leaving).toMatchObject({ uncertain: true }) // not a statement that it happened
    expect(state(store)).toBe('ready:2')
    expect(server.sent).toEqual(['POST /auth/logout [csrf-1]', 'GET /auth/me'])
  })

  it('checks after a sign-out without an answer: no session is found', async () => {
    const { store, server, leaving, check } = await unclearSignOut()
    check.fail(unauthenticated())
    expect(await leaving).toBe('done')
    expect(state(store)).toBe('signed-out:signed-out')
    expect(server.sent).toEqual(['POST /auth/logout [csrf-1]', 'GET /auth/me'])
  })

  it('refuses another sign-out until who is signed in has been checked', async () => {
    const { store, server, leaving, check } = await unclearSignOut()
    check.fail(network(false))
    expect(await leaving).toMatchObject({ uncertain: true })
    expect(state(store)).toBe('ready:1:failed')
    server.sent.length = 0
    expect(await outcome(store.signOut())).toBeInstanceOf(BusyError)
    expect(server.sent).toEqual([])
    const retried = store.retry()
    ;(await server.next('GET /auth/me')).answer(account())
    await retried
    const again = store.signOut()
    ;(await server.next('POST /auth/logout')).answer(undefined)
    await again
    expect(state(store)).toBe('signed-out:signed-out')
  })

  it('is not disturbed by other requests that find the session gone while signing out', async () => {
    const { store, server, tabs } = await signedIn()
    const read = outcome(store.call(api.getDashboard()))
    const pending = await server.next('GET /dashboard')
    const leaving = store.signOut()
    const logout = await server.next('POST /auth/logout')
    pending.fail(unauthenticated())
    expect(await read).toBeInstanceOf(StaleError)
    logout.answer(undefined)
    await leaving
    expect(state(store)).toBe('signed-out:signed-out')
    expect(tabs.state.announced).toBe(1)
  })

  it('replaces the temporary password, and the new token is used afterwards', async () => {
    const { store, server, tabs } = await signedIn(account(1, 'employee', true))
    const changing = store.changePassword({ current_password: 'old', new_password: 'new' })
    ;(await server.next('POST /auth/change-password')).answer(account(1, 'employee', false, 'csrf-after'))
    await changing
    expect(state(store)).toBe('ready:1')
    expect(tabs.state.announced).toBe(1)
    void outcome(store.call(change()))
    await server.next(CHANGE)
    expect(server.sent.at(-1)).toBe(`${CHANGE} [csrf-after]`)
  })

  it('is not disturbed by the old session disappearing while the password changes', async () => {
    const { store, server, tabs } = await signedIn(account(1, 'employee', false))
    const read = outcome(store.call(api.getDashboard()))
    const oldRead = await server.next('GET /dashboard')
    const changing = store.changePassword({ current_password: 'old', new_password: 'new' })
    const request = await server.next('POST /auth/change-password')
    expect(state(store)).toBe('ready:1:changing')
    oldRead.fail(unauthenticated())
    expect(await read).toBeInstanceOf(StaleError)
    server.sent.length = 0
    await store.revisit() // nothing is asked while the session is being replaced
    expect(await outcome(store.call(api.getDashboard()))).toBeInstanceOf(BusyError)
    expect(server.sent).toEqual([])
    tabs.notify()
    expect(state(store)).toBe('ready:1:changing')
    request.answer(account(1, 'employee', false, 'csrf-after'))
    await changing
    // The notification is not lost: it is looked at as soon as the change has finished.
    expect(state(store)).toBe('ready:1:checking')
    ;(await server.next('GET /auth/me')).answer(account(1, 'employee', false, 'csrf-after'))
    await settle()
    expect(state(store)).toBe('ready:1')
  })

  it.each([
    ['the same token', (r: Pending) => r.answer(account()), 'ready:1'],
    ['a new token', (r: Pending) => r.answer(account(1, 'employee', false, 'csrf-after')), 'ready:1'],
    ['another account', (r: Pending) => r.answer(account(2)), 'ready:2'],
    ['no session', (r: Pending) => r.fail(unauthenticated()), 'signed-out:ended'],
    ['a failed check', (r: Pending) => r.fail(network(false)), 'ready:1:failed'],
  ])('checks after a password change without an answer: %s', async (_name, respond, expected) => {
    const { store, server, tabs } = await signedIn()
    const changing = outcome(store.changePassword({ current_password: 'old', new_password: 'new' }))
    ;(await server.next('POST /auth/change-password')).fail(network(true))
    respond(await server.next('GET /auth/me'))
    expect(await changing).toMatchObject({ uncertain: true })
    expect(state(store)).toBe(expected)
    expect(server.sent).toEqual(['POST /auth/change-password [csrf-1]', 'GET /auth/me'])
    expect(tabs.state.announced).toBe(1)
  })

  it('does not sign out another account when the token was refused', async () => {
    const { store, server } = await signedIn()
    const leaving = outcome(store.signOut())
    ;(await server.next('POST /auth/logout')).fail(csrfFailed())
    ;(await server.next('GET /auth/me')).answer(account(2))
    expect(await leaving).toBeInstanceOf(StaleError)
    expect(state(store)).toBe('ready:2')
    expect(server.sent.filter((line) => line.startsWith('POST'))).toHaveLength(1)
  })
})

describe('what is kept', () => {
  it('never exposes the token in the state, and forgets it on sign-out', async () => {
    const { store, server } = await signedIn()
    expect(JSON.stringify(store.getState())).not.toContain('csrf-1')
    const leaving = store.signOut()
    ;(await server.next('POST /auth/logout')).answer(undefined)
    await leaving
    expect(JSON.stringify(store)).not.toContain('csrf-1')
  })

  it('tells listeners of a check that changed nothing only that it started and ended', async () => {
    const { store, server } = await signedIn()
    const seen: string[] = []
    const stop = store.subscribe(() => seen.push(state(store)))
    const same = store.revisit()
    ;(await server.next('GET /auth/me')).answer(account())
    await same
    expect(seen).toEqual(['ready:1:checking', 'ready:1'])
    stop()
  })
})

describe('checks that overlap', () => {
  it.each(['older first', 'newer first'])('use only the newest answer, %s', async (order) => {
    const { store, server } = await signedIn()
    const first = store.revisit()
    const older = await server.next('GET /auth/me')
    const second = store.changedElsewhere()
    const newer = await server.next('GET /auth/me')
    const answerOlder = () => older.answer(account(1, 'employee', false, 'csrf-old'))
    const answerNewer = () => newer.answer(account(1, 'employee', false, 'csrf-newest'))
    if (order === 'older first') {
      answerOlder()
      await settle()
      expect(state(store)).toBe('ready:1:checking') // an overtaken answer lifts nothing
      answerNewer()
    } else {
      answerNewer()
      await settle()
      answerOlder()
    }
    await Promise.all([first, second])
    expect(state(store)).toBe('ready:1')
    void outcome(store.call(change()))
    await server.next(CHANGE)
    expect(server.sent.at(-1)).toBe(`${CHANGE} [csrf-newest]`)
  })

  it('lets a failed older check change nothing', async () => {
    const { store, server } = await signedIn()
    const first = store.revisit()
    const older = await server.next('GET /auth/me')
    const second = store.revisit()
    const newer = await server.next('GET /auth/me')
    older.fail(unauthenticated())
    await settle()
    newer.answer(account())
    await Promise.all([first, second])
    expect(state(store)).toBe('ready:1')
  })

  it('does not let the first check at start-up overrule a notification', async () => {
    const server = scripted()
    const tabs = channel()
    const store = new SessionStore(server.send)
    store.connect(tabs.tab)
    const started = store.refresh()
    const first = await server.next('GET /auth/me')
    tabs.notify()
    const second = await server.next('GET /auth/me')
    second.answer(account(2))
    await settle()
    first.answer(account(1))
    await started
    expect(state(store)).toBe('ready:2')
  })

  it('drops work of the earlier session when the same account has a new one', async () => {
    const { store, server } = await signedIn()
    const read = outcome(store.call(api.getDashboard()))
    const pending = await server.next('GET /dashboard')
    const check = store.refresh()
    ;(await server.next('GET /auth/me')).answer(account(1, 'employee', false, 'csrf-other-session'))
    await check
    pending.answer({ total: 1 })
    expect(await read).toBeInstanceOf(StaleError)
  })

})

describe('when nobody is signed in', () => {
  /** Nothing may be sent to sign in while it is in doubt whether somebody already is. */
  async function refusesToSignIn(store: SessionStore, server: ReturnType<typeof scripted>) {
    const before = server.sent.length
    expect(await outcome(store.signIn(credentials))).toBeInstanceOf(BusyError)
    expect(server.sent).toHaveLength(before)
  }

  const causes = {
    'the tab is shown again': (store: SessionStore) => void store.revisit(),
    'another tab reports a change': (_store: SessionStore, notify: () => void) => notify(),
  }

  describe.each(Object.entries(causes))('and %s', (_cause, start) => {
    async function asked() {
      const session = await visitor()
      start(session.store, session.tabs.notify)
      expect(state(session.store)).toBe('signed-out:none:checking') // fenced before the answer
      return { ...session, check: await session.server.next('GET /auth/me') }
    }

    it('signs nobody in until the check has found no session', async () => {
      const { store, server, check } = await asked()
      await refusesToSignIn(store, server)
      check.fail(unauthenticated())
      await settle()
      expect(state(store)).toBe('signed-out:none')
      const signing = store.signIn(credentials)
      ;(await server.next('POST /auth/login')).answer(account())
      await signing
      expect(state(store)).toBe('ready:1')
    })

    it('takes the account the check finds, and signs nobody in over it', async () => {
      const { store, server, check } = await asked()
      await refusesToSignIn(store, server)
      check.answer(account(2))
      await settle()
      expect(state(store)).toBe('ready:2')
      await refusesToSignIn(store, server)
      expect(server.sent).toEqual(['GET /auth/me'])
    })

    it.each([
      ['no answer', network(false)],
      ['a server error', refusal(500, 'INTERNAL_ERROR')],
    ])('stays fenced after %s, until a check succeeds', async (_name, error) => {
      const { store, server, check } = await asked()
      check.fail(error)
      await settle()
      expect(state(store)).toBe('signed-out:none:failed')
      await refusesToSignIn(store, server)
      const retried = store.retry()
      expect(state(store)).toBe('signed-out:none:checking')
      ;(await server.next('GET /auth/me')).fail(unauthenticated())
      await retried
      expect(state(store)).toBe('signed-out:none')
    })
  })

  it.each(['older first', 'newer first'])('waits for the newest of a revisit and a notification, %s', async (order) => {
    const { store, server, tabs } = await visitor()
    void store.revisit()
    const older = await server.next('GET /auth/me')
    tabs.notify()
    const newer = await server.next('GET /auth/me')
    if (order === 'older first') {
      older.fail(unauthenticated())
      await settle()
      expect(state(store)).toBe('signed-out:none:checking') // an overtaken answer lifts nothing
      await refusesToSignIn(store, server)
      newer.answer(account(2))
    } else {
      newer.answer(account(2))
      await settle()
      older.fail(unauthenticated())
    }
    await settle()
    expect(state(store)).toBe('ready:2')
  })

  it.each([
    ['an answered', (r: Pending) => r.answer(account()), 'done'],
    ['a refused', (r: Pending) => r.fail(refusal(401, 'INVALID_CREDENTIALS')), 'INVALID_CREDENTIALS'],
  ])('looks again after %s sign-in during which a notification arrived', async (_name, respond, result) => {
    const { store, server, tabs } = await visitor()
    const signing = outcome(store.signIn(credentials))
    const login = await server.next('POST /auth/login')
    tabs.notify()
    await store.revisit() // nothing is asked while this tab is signing in
    expect(server.sent).toEqual(['POST /auth/login'])
    respond(login)
    const settled = await signing
    expect(settled === 'done' ? settled : (settled as ApiError).code).toBe(result)
    expect(state(store)).toMatch(/:checking$/)
    await refusesToSignIn(store, server)
    ;(await server.next('GET /auth/me')).answer(account())
    await settle()
    expect(state(store)).toBe('ready:1')
  })

  it('is never unfenced between an unclear sign-in and a notification waiting for it', async () => {
    const { store, server, tabs } = await visitor()
    const seen: string[] = []
    store.subscribe(() => seen.push(state(store)))
    const signing = outcome(store.signIn(credentials))
    const login = await server.next('POST /auth/login')
    tabs.notify()
    login.fail(network(true))
    ;(await server.next('GET /auth/me')).fail(unauthenticated())
    await signing
    expect(seen).not.toContain('signed-out:none') // not until the notification has been looked at
    ;(await server.next('GET /auth/me')).fail(unauthenticated())
    await settle()
    expect(state(store)).toBe('signed-out:none')
  })

  it('keeps why nobody is signed in across a check', async () => {
    const { store, server } = await signedIn()
    const leaving = store.signOut()
    ;(await server.next('POST /auth/logout')).answer(undefined)
    await leaving
    const again = store.revisit()
    expect(state(store)).toBe('signed-out:signed-out:checking')
    ;(await server.next('GET /auth/me')).fail(unauthenticated())
    await again
    expect(state(store)).toBe('signed-out:signed-out')
  })

  it('sends no password change or request of a user', async () => {
    const { store, server } = await visitor()
    expect(await outcome(store.changePassword({ current_password: 'a', new_password: 'b' }))).toBeInstanceOf(StaleError)
    expect(await outcome(store.call(change()))).toBeInstanceOf(StaleError)
    expect(server.sent).toEqual([])
  })

  it('refuses a sign-in over a session that exists', async () => {
    const { store, server } = await signedIn()
    expect(await outcome(store.signIn({ email: 'a@example.com', password: 'synthetic' }))).toBeInstanceOf(BusyError)
    expect(server.sent).toEqual([])
  })

  it('stays signed out when a notification arrived during its own sign-out', async () => {
    const { store, server, tabs } = await signedIn()
    const leaving = store.signOut()
    const logout = await server.next('POST /auth/logout')
    tabs.notify()
    logout.answer(undefined)
    await leaving
    ;(await server.next('GET /auth/me')).fail(unauthenticated())
    await settle()
    expect(state(store)).toBe('signed-out:signed-out')
  })
})

describe('after the session has ended', () => {
  it.each(['read', 'change'])('drops the answer to a %s sent before another request found it gone', async (kind) => {
    const { store, server } = await signedIn()
    const first = outcome(store.call(api.getDashboard()))
    const one = await server.next('GET /dashboard')
    const second: api.Operation<unknown> = kind === 'read' ? api.listTickets() : change()
    const other = outcome(store.call(second))
    const two = await server.next(kind === 'read' ? 'GET /tickets' : CHANGE)
    one.fail(unauthenticated())
    expect(await first).toMatchObject({ code: 'UNAUTHENTICATED' })
    two.answer({ items: [] })
    expect(await other).toMatchObject({ name: 'StaleError', changeMayBeSaved: kind === 'change' })
  })
})

describe('the session reference', () => {
  const mismatch = () => refusal(409, 'SESSION_MISMATCH')
  const renewed = () => account(1, 'employee', false, 'csrf-1b')
  const epoch = (store: SessionStore) => {
    const current = store.getState()
    return 'epoch' in current ? current.epoch : undefined
  }
  const requests: [string, string, (store: SessionStore) => Promise<unknown>][] = [
    ['a read', 'GET /dashboard', (store) => store.call(api.getDashboard())],
    ['a change', CHANGE, (store) => store.call(change())],
    ['a sign-out', 'POST /auth/logout', (store) => store.signOut()],
    ['a password change', 'POST /auth/change-password', (store) => store.changePassword({ current_password: 'a', new_password: 'b' })],
  ]

  describe.each(requests)('refused for %s', (_name, name, start) => {
    async function refused() {
      const { store, server } = await signedIn()
      const result = outcome(start(store))
      const pending = await server.next(name)
      expect(pending.ref).toBe('ref-of-csrf-1')
      pending.fail(mismatch())
      const check = await server.next('GET /auth/me')
      expect(check.ref).toBeUndefined()
      expect(state(store)).toMatch(/^ready:1:(checking|changing)$/) // fenced until the answer
      return { store, server, check, result }
    }
    const sentOnce = (server: ReturnType<typeof scripted>) => {
      expect(server.sent.map((entry) => entry.split(' [')[0])).toEqual([name, 'GET /auth/me'])
      expect(server.waiting).toEqual([])
    }

    it('the same account: the refusal is passed on and nothing is sent again', async () => {
      const { store, server, check, result } = await refused()
      const before = epoch(store)!
      check.answer(renewed())
      expect(await result).toMatchObject({ code: 'SESSION_MISMATCH' })
      expect(state(store)).toBe('ready:1')
      expect(epoch(store)).toBe(before + 1)
      sentOnce(server)
      void outcome(store.call(api.getDashboard())) // asked for afresh: the new session is named
      expect((await server.next('GET /dashboard')).ref).toBe('ref-of-csrf-1b')
    })

    it.each([
      ['another account', account(2), 'ready:2'],
      ['another role', account(1, 'admin', false, 'csrf-1b'), 'ready:1'],
    ])('%s: the refusal is dropped', async (_who, answer, expected) => {
      const { store, server, check, result } = await refused()
      check.answer(answer)
      expect(await result).toBeInstanceOf(StaleError)
      expect(state(store)).toBe(expected)
      sentOnce(server)
    })

    it('no session: signed out', async () => {
      const { store, server, check, result } = await refused()
      check.fail(unauthenticated())
      await result
      expect(state(store)).toMatch(/^signed-out/)
      sentOnce(server)
    })

    it('a failed check: stays fenced', async () => {
      const { store, server, check, result } = await refused()
      check.fail(network(false))
      expect(await result).toMatchObject({ code: 'SESSION_MISMATCH' })
      expect(state(store)).toBe('ready:1:failed')
      sentOnce(server)
    })
  })

  it.each([
    ['another status', refusal(403, 'SESSION_MISMATCH')],
    ['an uncertain answer', refusal(409, 'SESSION_MISMATCH', true)],
    ['another 409', refusal(409, 'VERSION_CONFLICT')],
  ])('is not taken as refused with %s', async (_name, error) => {
    const { store, server } = await signedIn()
    const result = outcome(store.call(api.getDashboard()))
    ;(await server.next('GET /dashboard')).fail(error)
    expect(await result).toBe(error)
    expect(state(store)).toBe('ready:1')
    expect(server.sent).toEqual(['GET /dashboard'])
  })

  it('checks once for two refusals together, and drops the second', async () => {
    const { store, server } = await signedIn()
    const first = outcome(store.call(api.getDashboard()))
    const second = outcome(store.call(api.getDashboard()))
    const a = await server.next('GET /dashboard')
    const b = await server.next('GET /dashboard')
    a.fail(mismatch())
    const check = await server.next('GET /auth/me')
    b.fail(mismatch())
    expect(await second).toBeInstanceOf(StaleError)
    check.answer(renewed())
    expect(await first).toMatchObject({ code: 'SESSION_MISMATCH' })
    expect(server.sent.filter((entry) => entry === 'GET /auth/me')).toHaveLength(1)
  })

  it.each(['answer', 'refusal'])('drops a held %s once the same account has a new session', async (kind) => {
    const { store, server } = await signedIn()
    const result = outcome(store.call(api.getDashboard()))
    const pending = await server.next('GET /dashboard')
    const again = store.refresh()
    ;(await server.next('GET /auth/me')).answer(renewed())
    await again
    server.sent.length = 0
    if (kind === 'answer') pending.answer({ total: 99 })
    else pending.fail(mismatch())
    expect(await result).toBeInstanceOf(StaleError)
    expect(server.sent).toEqual([])
    expect(state(store)).toBe('ready:1')
  })

  it('keeps the epoch for the same session, and is in neither the state nor an error', async () => {
    const { store, server } = await signedIn()
    const before = store.getState()
    const again = store.refresh()
    ;(await server.next('GET /auth/me')).answer(account())
    await again
    expect(epoch(store)).toBe('epoch' in before ? before.epoch : undefined)
    const result = outcome(store.call(api.getDashboard()))
    ;(await server.next('GET /dashboard')).fail(mismatch())
    ;(await server.next('GET /auth/me')).answer(renewed())
    const error = (await result) as Error
    expect(JSON.stringify([store.getState(), error, error.message])).not.toContain('ref-of')
  })

  it('is forgotten at sign-out, and the next sign-in is named by its own', async () => {
    const { store, server } = await signedIn()
    const out = store.signOut()
    ;(await server.next('POST /auth/logout')).answer(undefined)
    await out
    const back = store.signIn(credentials)
    const login = await server.next('POST /auth/login')
    expect(login.ref).toBeUndefined()
    login.answer(account(2))
    await back
    void outcome(store.call(api.getDashboard()))
    expect((await server.next('GET /dashboard')).ref).toBe('ref-of-csrf-2')
  })
})
