import { afterEach, describe, expect, it, vi } from 'vitest'
import { createSend, TIMEOUT_MS } from './client.ts'
import { CONTRACT } from './contract.ts'
import { ApiError, describeError, parseErrorBody, parseRetryAfter, waitText } from './errors.ts'
import * as api from './operations.ts'

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json', ...headers } })

const failure = (status: number, code: string, details: unknown[] = []) =>
  json(status, { error: { code, message: `Message for ${code}`, details } })

function answering(...answers: (Response | Error)[]) {
  const fetchImpl = vi.fn(async () => {
    const next = answers.shift()
    if (!next) throw new Error('unexpected request')
    if (next instanceof Error) throw next
    return next
  })
  return { send: createSend(fetchImpl as unknown as typeof fetch), fetchImpl }
}

const requestOf = (fetchImpl: ReturnType<typeof answering>['fetchImpl']) =>
  fetchImpl.mock.calls[0] as unknown as [string, RequestInit]

async function caught(promise: Promise<unknown>): Promise<ApiError> {
  const error = await promise.then(
    () => expect.fail('it did not fail'),
    (reason: unknown) => reason,
  )
  expect(error).toBeInstanceOf(ApiError)
  return error as ApiError
}

afterEach(() => vi.useRealTimers())

const aTicket = {
  id: 1, title: 'A title', description: 'A description', priority: 'low', status: 'open',
  requester: { id: 1, full_name: 'A' }, assignee: null, version: 1,
  created_at: '2026-11-30T00:00:00Z', updated_at: '2026-11-30T00:00:00Z', resolved_at: null, closed_at: null,
}
const aDashboard = { by_status: { open: 0, in_progress: 0, resolved: 0, closed: 0 }, total: 0 }

describe('the request', () => {
  it('stays on this origin and sends the CSRF token only with a change', async () => {
    const { send, fetchImpl } = answering(json(201, aTicket))
    await send(api.createTicket({ title: 'A title', description: 'A description', priority: 'low' }), {
      csrfToken: 'token-1',
    })
    const [url, init] = requestOf(fetchImpl)
    expect(url).toBe('/api/v1/tickets')
    expect(init).toMatchObject({ method: 'POST', mode: 'same-origin', credentials: 'same-origin', redirect: 'error', cache: 'no-store' })
    expect(init.headers).toEqual({ Accept: 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': 'token-1' })
    expect(url).not.toContain('token-1')
  })

  it('sends no token with a read, and no content type without a body', async () => {
    const read = answering(json(200, aDashboard))
    await read.send(api.getDashboard(), { csrfToken: 'token-1' })
    expect(requestOf(read.fetchImpl)[1].headers).toEqual({ Accept: 'application/json' })

    const bare = answering(new Response(null, { status: 204 }))
    expect(await bare.send(api.logout(), { csrfToken: 't' })).toBeUndefined()
    expect(requestOf(bare.fetchImpl)[1].headers).toEqual({ Accept: 'application/json', 'X-CSRF-Token': 't' })
    expect(requestOf(bare.fetchImpl)[1].body).toBeUndefined()
  })

  it.each([
    'https://elsewhere.example/api/v1/me', '//elsewhere.example/api/v1/', '/api/v2/me',
    '/api/v1/../../x', '/api/v1/%2e%2e/x', '/api/v1/a\\b', '/api/v1//x', '/api/v1/a#b',
  ])('refuses to send anything to %s', async (path) => {
    const { send, fetchImpl } = answering()
    await expect(send({ method: 'POST', path, status: 200 }, { csrfToken: 'secret' })).rejects.toThrow('Not an API path')
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('puts only whole positive numbers into paths, and filters into the query', () => {
    expect(api.getTicket(7).path).toBe('/api/v1/tickets/7')
    for (const bad of [0, -1, 1.5, Number.NaN]) expect(() => api.getTicket(bad)).toThrow('valid id')
    expect(api.listTickets({ status: 'open', page: 2 }).path).toBe('/api/v1/tickets?status=open&page=2')
    expect(api.listAccounts({ is_active: false }).path).toBe('/api/v1/users?is_active=false')
    expect(api.listTickets().path).toBe('/api/v1/tickets')
  })
})

describe('the session reference header', () => {
  const password = { temporary_password: 'x' }
  const account = { email: 'a@example.com', full_name: 'A', role: 'employee' as const, ...password }
  const bound: api.Operation<unknown>[] = [
    api.logout(), api.changePassword({ current_password: 'a', new_password: 'b' }), api.getDashboard(),
    api.listTickets(), api.createTicket({ title: 'x', description: 'y', priority: 'low' }), api.getTicket(1),
    api.assignTicket(1, { assignee_id: null, version: 1 }), api.changeStatus(1, { status: 'closed', version: 1 }),
    api.listAccounts(), api.getAccount(1), api.createAccount(account), api.updateAccount(1, {}),
    api.resetAccountPassword(1, password),
  ]
  const unbound: api.Operation<unknown>[] = [
    api.health(), api.login({ email: 'a@example.com', password: 'x' }), api.me(),
    api.demoAccounts(), api.demoLogin('employee'),
  ]
  const template = ({ method, path }: api.Operation<unknown>) =>
    `${method.toLowerCase()} ${path.replace('/tickets/1', '/tickets/{ticket_id}').replace('/users/1', '/users/{user_id}')}`

  it('covers every operation of the API', () => {
    expect(bound).toHaveLength(13)
    expect([...bound, ...unbound].map(template).sort()).toEqual(
      CONTRACT.map((entry) => `${entry.method} ${entry.path}`).sort(),
    )
  })

  it.each([...bound.map((op) => [template(op), op, 'ref-1'] as const), ...unbound.map((op) => [template(op), op, undefined] as const)])(
    '%s',
    async (_name, operation, expected) => {
      const { send, fetchImpl } = answering(failure(409, 'SESSION_MISMATCH'))
      const error = await caught(send(operation, { sessionRef: 'ref-1' }))
      const [url, init] = requestOf(fetchImpl)
      expect((init.headers as Record<string, string>)['X-Session-Ref']).toBe(expected)
      expect(url).not.toContain('ref-1')
      expect(describeError(error)).toBe('Your session changed, so nothing was done. Try again.')
      expect(fetchImpl).toHaveBeenCalledTimes(1)
    },
  )
})

describe('success', () => {
  const signedIn = {
    user: { id: 1, email: 'a@example.com', full_name: 'A', role: 'admin', must_change_password: false },
    csrf_token: 'token_A-1',
    session_ref: 'r'.repeat(43),
  }
  const user = (changes: object) => ({ ...signedIn, user: { ...signedIn.user, ...changes } })
  const credentials = { email: 'a@example.com', password: 'synthetic' }
  const passwords = { current_password: 'a', new_password: 'b' }

  it('accepts the account from sign-in, /auth/me and password change', async () => {
    const { send } = answering(json(200, signedIn), json(200, signedIn), json(200, signedIn))
    expect(await send(api.login(credentials))).toEqual(signedIn)
    expect(await send(api.me())).toEqual(signedIn)
    expect(await send(api.changePassword(passwords))).toEqual(signedIn)
  })

  it.each([
    ['an empty object', {}],
    ['a list', []],
    ['null', null],
    ['no user', { csrf_token: 'x' }],
    ['a user that is a list', { ...signedIn, user: [] }],
    ['an id of zero', user({ id: 0 })],
    ['a fractional id', user({ id: 1.5 })],
    ['an id as text', user({ id: '1' })],
    ['an id too large to be exact', user({ id: 2 ** 60 })],
    ['an unknown role', user({ role: 'owner' })],
    ['no role', user({ role: undefined })],
    ['a password state as text', user({ must_change_password: 'false' })],
    ['no password state', user({ must_change_password: undefined })],
    ['no email', user({ email: null })],
    ['an empty name', user({ full_name: '' })],
    ['no token', { user: signedIn.user }],
    ['an empty token', { ...signedIn, csrf_token: '' }],
    ['a token with a line break', { ...signedIn, csrf_token: 'a\r\nb' }],
    ['a token that is a number', { ...signedIn, csrf_token: 5 }],
    ['no session reference', { ...signedIn, session_ref: undefined }],
    ['a short session reference', { ...signedIn, session_ref: 'r'.repeat(42) }],
    ['a long session reference', { ...signedIn, session_ref: 'r'.repeat(44) }],
    ['a padded session reference', { ...signedIn, session_ref: `${'r'.repeat(42)}=` }],
    ['a session reference with a line break', { ...signedIn, session_ref: `${'r'.repeat(42)}\n` }],
    ['a session reference that is a number', { ...signedIn, session_ref: 5 }],
  ])('refuses a session answer with %s, as uncertain for a change', async (_name, body) => {
    const { send } = answering(json(200, body), json(200, body), json(200, body))
    expect(await caught(send(api.me()))).toMatchObject({ code: 'BAD_RESPONSE', uncertain: false })
    expect(await caught(send(api.login(credentials)))).toMatchObject({ code: 'BAD_RESPONSE', uncertain: true })
    expect(await caught(send(api.changePassword(passwords)))).toMatchObject({ code: 'BAD_RESPONSE', uncertain: true })
  })

  const noContent = () => new Response(null, { status: 204 })

  it.each<[string, api.Operation<unknown>, () => Response, boolean]>([
    ['200 for sign-out', api.logout(), () => json(200, {}), true],
    ['202 for sign-out', api.logout(), () => json(202, {}), true],
    ['204 for /auth/me', api.me(), noContent, false],
    ['201 for /auth/me', api.me(), () => json(201, signedIn), false],
    ['204 for sign-in', api.login(credentials), noContent, true],
    ['204 for a read', api.getDashboard(), noContent, false],
    ['200 for a new ticket', api.createTicket({ title: 'x', description: 'y', priority: 'low' }), () => json(200, {}), true],
    ['200 for a password reset', api.resetAccountPassword(1, { temporary_password: 'x' }), () => json(200, {}), true],
    ['a list for a read', api.getDashboard(), () => json(200, []), false],
  ])('does not accept %s', async (_name, operation, answer, uncertain) => {
    const { send } = answering(answer())
    expect(await caught(send(operation))).toMatchObject({ code: 'BAD_RESPONSE', uncertain })
  })

  it('knows the statuses the API documents', () => {
    expect(api.logout().status).toBe(204)
    expect(api.resetAccountPassword(1, { temporary_password: 'x' }).status).toBe(204)
    expect(api.createTicket({ title: 'x', description: 'y', priority: 'low' }).status).toBe(201)
    expect(api.createAccount({ email: 'a@example.com', full_name: 'A', role: 'admin', temporary_password: 'x' }).status).toBe(201)
    expect(api.updateAccount(1, {}).status).toBe(200)
  })
})

describe('failures', () => {
  it('reads the single error shape, the field messages and Retry-After', async () => {
    const { send } = answering(
      json(429, { error: { code: 'RATE_LIMITED', message: 'Too many', details: [] } }, { 'Retry-After': '90' }),
      failure(422, 'VALIDATION_ERROR', [{ field: 'title', message: 'Value error, Must be 5-150 characters' }, { bad: 1 }]),
    )
    const limited = await caught(send(api.getDashboard()))
    expect(limited).toMatchObject({ status: 429, code: 'RATE_LIMITED', retryAfter: 90, uncertain: false })
    expect(describeError(limited)).toBe('Too many attempts. Try again in 2 minutes.')
    const invalid = await caught(send(api.getDashboard()))
    expect(invalid.fields).toEqual([{ field: 'title', message: 'Must be 5-150 characters' }])
  })

  it.each([
    ['a network failure', new TypeError('failed to fetch'), 'NETWORK'],
    ['a page that is not JSON', new Response('<html>', { status: 502 }), 'BAD_RESPONSE'],
    ['JSON that is not the error shape', json(500, { detail: 'x' }), 'BAD_RESPONSE'],
    ['a success that is not an object', json(200, 5), 'BAD_RESPONSE'],
  ])('is uncertain for a change and not for a read: %s', async (_name, answer, code) => {
    const clone = () => (answer instanceof Response ? answer.clone() : answer)
    const change = answering(clone())
    const error = await caught(change.send(api.createAccount({ email: 'a@example.com', full_name: 'A', role: 'employee', temporary_password: 'x' })))
    expect(error).toMatchObject({ code, uncertain: true })
    expect(describeError(error)).toMatch('may or may not have been saved')
    expect(change.fetchImpl).toHaveBeenCalledTimes(1) // never sent again by itself

    const read = answering(clone())
    expect(await caught(read.send(api.getDashboard()))).toMatchObject({ code, uncertain: false })
    expect(read.fetchImpl).toHaveBeenCalledTimes(1)
  })

  it('treats a server failure on a change as uncertain, and a refusal as certain', async () => {
    const { send } = answering(failure(500, 'INTERNAL_ERROR'), failure(409, 'VERSION_CONFLICT'), failure(409, 'CONCURRENT_UPDATE'))
    const change = api.changeStatus(1, { status: 'closed', version: 1 })
    expect(await caught(send(change))).toMatchObject({ code: 'INTERNAL_ERROR', uncertain: true })
    expect(await caught(send(change))).toMatchObject({ code: 'VERSION_CONFLICT', uncertain: false })
    expect(describeError(await caught(send(change)))).toBe('The service is busy. Try again.')
  })

  it('says that a refused token changed nothing', async () => {
    const { send } = answering(failure(403, 'CSRF_FAILED'))
    const error = await caught(send(api.changeStatus(1, { status: 'closed', version: 1 })))
    expect(describeError(error)).toBe('The request was refused and nothing was done. Try again.')
  })

  const hanging = () =>
    createSend(((_url: string, init: RequestInit) =>
      new Promise((_resolve, reject) => {
        init.signal!.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')))
      })) as typeof fetch)

  it('gives up after the time limit', async () => {
    vi.useFakeTimers()
    const result = caught(hanging()(api.logout()))
    await vi.advanceTimersByTimeAsync(TIMEOUT_MS)
    expect(await result).toMatchObject({ code: 'TIMEOUT', uncertain: true })
  })

  it('can be cancelled by the caller', async () => {
    const controller = new AbortController()
    const result = caught(hanging()(api.getDashboard(), { signal: controller.signal }))
    controller.abort()
    expect(await result).toMatchObject({ code: 'ABORTED', uncertain: false })
  })

  it('does not send, and claims nothing uncertain, when cancelled before it starts', async () => {
    const { send, fetchImpl } = answering()
    const error = await caught(send(api.logout(), { signal: AbortSignal.abort() }))
    expect(error).toMatchObject({ code: 'ABORTED', uncertain: false })
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('parses only well formed values', () => {
    expect(parseRetryAfter('7')).toBe(7)
    for (const bad of [null, '', '-1', '1.5', 'soon', 'Wed, 21 Oct 2026 07:28:00 GMT']) {
      expect(parseRetryAfter(bad)).toBeNull()
    }
    for (const bad of [null, {}, { error: 'x' }, { error: { code: 1, message: 'x' } }]) {
      expect(parseErrorBody(bad)).toBeNull()
    }
    expect([waitText(1), waitText(59), waitText(60), waitText(61)]).toEqual(['1 second', '59 seconds', '1 minute', '2 minutes'])
  })
})
