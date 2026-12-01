// What the frontend expects of the API: every operation and the fields of every answer.
// `satisfies` makes the compiler refuse a list that does not match its type exactly, and
// tests/e2e/ui/contract.spec.ts compares the lists with the running API's OpenAPI document.
// Request bodies are not covered: the API does not describe them.

import type * as T from './types.ts'

/** A field is either plain (true) or an object with fields of its own. */
export interface Shape {
  [field: string]: true | Shape
}

type Fields<Type> = Record<keyof Type, true | Shape>

const SESSION_USER = {
  id: true, email: true, full_name: true, role: true, must_change_password: true,
} satisfies Fields<T.SessionUser>

const SIGNED_IN = { user: SESSION_USER, csrf_token: true, session_ref: true } satisfies Fields<T.SignedIn>

const DEMO_ACCOUNTS = {
  accounts: { role: true, full_name: true } satisfies Fields<T.DemoAccount>,
} satisfies Fields<T.DemoAccounts>

const ACCOUNT = {
  id: true, email: true, full_name: true, role: true, is_active: true, must_change_password: true,
} satisfies Fields<T.Account>

const PERSON = { id: true, full_name: true } satisfies Fields<T.Person>

const TICKET = {
  id: true, title: true, description: true, priority: true, status: true, requester: PERSON,
  assignee: PERSON, version: true, created_at: true, updated_at: true, resolved_at: true,
  closed_at: true,
} satisfies Fields<T.Ticket>

const page = (item: Shape) =>
  ({ items: item, page: true, page_size: true, total: true }) satisfies Fields<T.Page<unknown>>

const DASHBOARD = {
  by_status: {
    open: true, in_progress: true, resolved: true, closed: true,
  } satisfies Fields<T.Dashboard['by_status']>,
  total: true,
  unassigned: true,
} satisfies Fields<Required<T.Dashboard>>

/** `answer` is null for 204 and for the health check, whose answer is an open object. */
export const CONTRACT: { method: string; path: string; answer: Shape | null }[] = [
  { method: 'get', path: '/api/v1/health', answer: null },
  { method: 'post', path: '/api/v1/auth/login', answer: SIGNED_IN },
  { method: 'get', path: '/api/v1/auth/demo-accounts', answer: DEMO_ACCOUNTS },
  { method: 'post', path: '/api/v1/auth/demo-login', answer: SIGNED_IN },
  { method: 'post', path: '/api/v1/auth/logout', answer: null },
  { method: 'get', path: '/api/v1/auth/me', answer: SIGNED_IN },
  { method: 'post', path: '/api/v1/auth/change-password', answer: SIGNED_IN },
  { method: 'get', path: '/api/v1/dashboard', answer: DASHBOARD },
  { method: 'get', path: '/api/v1/tickets', answer: page(TICKET) },
  { method: 'post', path: '/api/v1/tickets', answer: TICKET },
  { method: 'get', path: '/api/v1/tickets/{ticket_id}', answer: TICKET },
  { method: 'put', path: '/api/v1/tickets/{ticket_id}/assignee', answer: TICKET },
  { method: 'post', path: '/api/v1/tickets/{ticket_id}/status', answer: TICKET },
  { method: 'get', path: '/api/v1/users', answer: page(ACCOUNT) },
  { method: 'post', path: '/api/v1/users', answer: ACCOUNT },
  { method: 'get', path: '/api/v1/users/{user_id}', answer: ACCOUNT },
  { method: 'patch', path: '/api/v1/users/{user_id}', answer: ACCOUNT },
  { method: 'post', path: '/api/v1/users/{user_id}/reset-password', answer: null },
]
