// One typed description per API operation. They only describe a request: the session sends it,
// adds the session reference and CSRF token, and drops answers that arrive after the account has
// changed. An operation is bound to a session unless it says otherwise.

import type * as T from './types.ts'
import { isAccount, isDashboard, isDemoAccounts, isPageOf, isSignedIn, isTicket } from './validate.ts'

export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH'

export interface Operation<Result> {
  method: Method
  path: string
  body?: unknown
  /** The only status that counts as success. */
  status: number
  /** Not made under a session, so no session reference goes with it. */
  unbound?: boolean
  /** Checks a success answer further. Every answer with a body must at least be an object. */
  accepts?: (body: unknown) => boolean
  /** Never set; carries the result type. */
  result?: Result
}

const BASE = '/api/v1'

function operation<Result>(
  method: Method,
  path: string,
  body?: unknown,
  status = 200,
): Operation<Result> {
  return { method, path: BASE + path, body, status }
}

/** Sign-in, /auth/me and password change answer with the account, CSRF token and reference. */
function session(method: Method, path: string, body?: unknown): Operation<T.SignedIn> {
  return { ...operation<T.SignedIn>(method, path, body), accepts: isSignedIn }
}

/** The success answer must also pass `accepts`, or it is not taken as an answer at all. */
const checked = <Result>(base: Operation<Result>, accepts: (body: unknown) => boolean): Operation<Result> => ({
  ...base,
  accepts,
})

function query(values: Record<string, string | number | boolean | undefined>): string {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(values)) {
    if (value !== undefined) params.set(name, String(value))
  }
  const text = params.toString()
  return text ? `?${text}` : ''
}

// Ids go into paths, so nothing but a positive whole number is accepted.
function id(value: number): number {
  if (!Number.isSafeInteger(value) || value < 1) throw new Error('Not a valid id')
  return value
}

export const health = () => ({ ...operation<T.Health>('GET', '/health'), unbound: true })

export const login = (body: T.LoginRequest) => ({ ...session('POST', '/auth/login', body), unbound: true })
export const demoAccounts = () => ({
  ...operation<T.DemoAccounts>('GET', '/auth/demo-accounts'),
  accepts: isDemoAccounts,
  unbound: true,
})
export const demoLogin = (role: T.Role) => ({ ...session('POST', '/auth/demo-login', { role }), unbound: true })
export const logout = () => operation<void>('POST', '/auth/logout', undefined, 204)
export const me = () => ({ ...session('GET', '/auth/me'), unbound: true })
export const changePassword = (body: T.ChangePasswordRequest) =>
  session('POST', '/auth/change-password', body)

export const getDashboard = () => checked(operation<T.Dashboard>('GET', '/dashboard'), isDashboard)

export interface TicketFilters {
  status?: T.TicketStatus
  priority?: T.Priority
  page?: number
  page_size?: number
}

export const listTickets = (filters: TicketFilters = {}) =>
  checked(operation<T.Page<T.Ticket>>('GET', `/tickets${query({ ...filters })}`), isPageOf(isTicket))
export const createTicket = (body: T.CreateTicketRequest) =>
  checked(operation<T.Ticket>('POST', '/tickets', body, 201), isTicket)
export const getTicket = (ticket: number) =>
  checked(operation<T.Ticket>('GET', `/tickets/${id(ticket)}`), isTicket)
export const assignTicket = (ticket: number, body: T.AssignRequest) =>
  checked(operation<T.Ticket>('PUT', `/tickets/${id(ticket)}/assignee`, body), isTicket)
export const changeStatus = (ticket: number, body: T.StatusRequest) =>
  checked(operation<T.Ticket>('POST', `/tickets/${id(ticket)}/status`, body), isTicket)

export interface AccountFilters {
  role?: T.Role
  is_active?: boolean
  page?: number
  page_size?: number
}

export const listAccounts = (filters: AccountFilters = {}) =>
  checked(operation<T.Page<T.Account>>('GET', `/users${query({ ...filters })}`), isPageOf(isAccount))
export const getAccount = (account: number) =>
  checked(operation<T.Account>('GET', `/users/${id(account)}`), isAccount)
export const createAccount = (body: T.CreateAccountRequest) =>
  checked(operation<T.Account>('POST', '/users', body, 201), isAccount)
export const updateAccount = (account: number, body: T.UpdateAccountRequest) =>
  checked(operation<T.Account>('PATCH', `/users/${id(account)}`, body), isAccount)
export const resetAccountPassword = (account: number, body: T.ResetPasswordRequest) =>
  operation<void>('POST', `/users/${id(account)}/reset-password`, body, 204)
