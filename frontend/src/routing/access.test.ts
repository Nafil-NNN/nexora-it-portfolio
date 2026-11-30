import { describe, expect, it } from 'vitest'
import type { Role } from '../api/types.ts'
import { characterCount } from '../lib/text.ts'
import { latestOnly, StaleError } from '../session/stale.ts'
import type { SessionState } from '../session/store.ts'
import { decide, ROUTES, safeReturnTo } from './access.ts'

const user = (role: Role) => ({ id: 1, email: 'a@example.com', full_name: 'A', role, must_change_password: false })
const ready = (role: Role): SessionState => ({ status: 'ready', user: user(role), check: 'confirmed', epoch: 1 })
const at = (pathname: string, search = '') => ({ pathname, search })

// The route table of the documented access rules. Y: shown. -: "You do not have access".
const MATRIX: Record<string, string> = {
  '/login': 'redirect redirect redirect',
  '/change-password': 'Y Y Y',
  '/': 'Y Y Y',
  '/tickets': 'Y Y Y',
  '/tickets/new': 'Y - -',
  '/tickets/:id': 'Y Y Y',
  '/admin/users': '- - Y',
  '/admin/users/new': '- - Y',
  '/admin/users/:id': '- - Y',
  '*': 'Y Y Y',
}

describe('routes', () => {
  it('covers exactly the designed routes', () => {
    expect(ROUTES.map((route) => route.path).sort()).toEqual(Object.keys(MATRIX).sort())
  })

  it.each(ROUTES)('shows $path to the right roles', (route) => {
    const seen = (['employee', 'it_support', 'admin'] as const).map((role) => {
      const result = decide(ready(role), route.access, at(route.path)).show
      return result === 'page' ? 'Y' : result === 'forbidden' ? '-' : result
    })
    expect(seen.join(' ')).toBe(MATRIX[route.path])
  })

  it.each(ROUTES)('sends a visitor from $path to sign in', (route) => {
    const path = route.path === '*' ? '/no/such/page' : route.path.replace(':id', '7')
    // An unknown page is not somewhere to come back to.
    const back = route.path === '*' ? '/' : path
    const result = decide({ status: 'signed-out', reason: 'none', check: 'confirmed' }, route.access, at(path))
    if (path === '/login') expect(result).toEqual({ show: 'page' })
    else expect(result).toMatchObject({ show: 'redirect', to: '/login', returnTo: back })
  })

  it.each(ROUTES)('keeps a temporary password at $path to the change screen', (route) => {
    const session: SessionState = { status: 'must-change-password', user: user('admin'), check: 'confirmed', epoch: 1 }
    const result = decide(session, route.access, at(route.path))
    if (route.path === '/change-password') expect(result).toEqual({ show: 'page' })
    else expect(result).toEqual({ show: 'redirect', to: '/change-password' })
  })

  it('shows nothing of a page while the session is unknown', () => {
    expect(decide({ status: 'loading' }, ['admin'], at('/admin/users'))).toEqual({ show: 'loading' })
    expect(decide({ status: 'unreachable' }, 'signed-out', at('/login'))).toEqual({ show: 'unreachable' })
  })

  it('returns to the requested page after signing in, but not after signing out on purpose', () => {
    expect(decide({ status: 'signed-out', reason: 'ended', check: 'confirmed' }, ['admin'], at('/tickets', '?page=2')))
      .toMatchObject({ returnTo: '/tickets?page=2' })
    expect(decide({ status: 'signed-out', reason: 'signed-out', check: 'confirmed' }, ['admin'], at('/tickets')))
      .toEqual({ show: 'redirect', to: '/login', returnTo: undefined })
    expect(decide(ready('admin'), 'signed-out', at('/login'), '/admin/users')).toEqual({
      show: 'redirect', to: '/admin/users',
    })
  })

  it.each([
    '/', '/tickets', '/tickets/new', '/tickets/7', '/admin/users', '/admin/users/new', '/admin/users/3',
    '/change-password', '/tickets?status=in_progress&priority=high&page=2', '/admin/users?is_active=false',
  ])('returns to the known page %s', (value) => {
    expect(safeReturnTo(value)).toBe(value)
  })

  it.each([
    // elsewhere
    '//evil.example', '/\\evil.example', 'https://evil.example', 'javascript:alert(1)', 'tickets', '',
    // control characters and spaces
    '/\t/evil.example', '/\n/evil.example', '/tickets\r\n', '/tickets\u0000', '/tic kets', ' /tickets',
    '/tickets\u007f', '/tickets?page=1\n',
    // encoded and other separators
    '/%2f%2fevil.example', '/%5Cevil.example', '/tickets%2F7', '/admin%2fusers', '/%2e%2e/x', '/a\\b',
    '/tickets\u2215x', '/tickets;x', '/tickets?next=%2F%2Fevil.example', '/tickets?next=//evil.example',
    // dot segments and doubled or trailing slashes
    '/.', '/..', '/./tickets', '/tickets/..', '/tickets/../admin/users', '/tickets//7', '/tickets/',
    // the sign-in page under any name
    '/login', '/login?x=1', '/login/', '/Login', '/LOGIN', '/./login', '/%6cogin', '/login#x', '//login',
    // not a page of this application, or not written exactly
    '/nowhere', '/api/v1/auth/logout', '/gallery.html', '/Tickets', '/tickets/0', '/tickets/-1',
    '/tickets/7/x', '/tickets/1234567890123456', '/tickets#top', '/tickets?', '/tickets?a=1&',
    `/tickets?page=${'1'.repeat(200)}`,
    undefined, 7, null, ['/tickets'],
  ])('never returns to %j', (value) => {
    expect(safeReturnTo(value)).toBe('/')
  })
})

describe('latestOnly', () => {
  it('drops the older of two reads, whichever answers first', async () => {
    const reads = latestOnly()
    const answers: ((value: string) => void)[] = []
    const signals: AbortSignal[] = []
    const start = () =>
      reads.run((signal) => {
        signals.push(signal)
        return new Promise<string>((resolve) => answers.push(resolve))
      })
    const older = start()
    const newer = start()
    expect(signals.map((signal) => signal.aborted)).toEqual([true, false])
    answers[1]('new')
    answers[0]('old')
    await expect(newer).resolves.toBe('new')
    await expect(older).rejects.toThrow(StaleError)
  })

  it('reports the failure of the current read only, and nothing after cancel', async () => {
    const reads = latestOnly()
    await expect(reads.run(() => Promise.reject(new Error('current')))).rejects.toThrow('current')
    let fail: (error: Error) => void = () => {}
    const pending = reads.run(() => new Promise<string>((_resolve, reject) => (fail = reject)))
    reads.cancel()
    fail(new Error('late'))
    await expect(pending).rejects.toThrow(StaleError)
  })
})

describe('characterCount', () => {
  it('counts as the API does: trimmed, in code points', () => {
    expect(characterCount('  abc  ')).toBe(3)
    expect(characterCount('a👍b')).toBe(3)
    expect('a👍b'.length).toBe(4)
  })
})
