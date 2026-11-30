// Who may see which route. This only decides what is shown: the API decides what is allowed.

import type { Role } from '../api/types.ts'
import type { SessionState } from '../session/store.ts'

/** 'signed-out' only for visitors; 'account' for anyone signed in, also with a temporary password. */
export type Access = 'signed-out' | 'account' | readonly Role[]

export const EVERYONE: readonly Role[] = ['employee', 'it_support', 'admin']

export interface RouteInfo {
  path: string
  title: string
  access: Access
}

export const ROUTES: readonly RouteInfo[] = [
  { path: '/login', title: 'Sign in', access: 'signed-out' },
  { path: '/change-password', title: 'Change password', access: 'account' },
  { path: '/', title: 'Dashboard', access: EVERYONE },
  { path: '/tickets', title: 'Tickets', access: EVERYONE },
  { path: '/tickets/new', title: 'New ticket', access: ['employee'] },
  { path: '/tickets/:id', title: 'Ticket', access: EVERYONE },
  { path: '/admin/users', title: 'Users', access: ['admin'] },
  { path: '/admin/users/new', title: 'New user', access: ['admin'] },
  { path: '/admin/users/:id', title: 'User', access: ['admin'] },
  { path: '*', title: 'Not found', access: EVERYONE },
]

export type Decision =
  | { show: 'loading' | 'unreachable' | 'page' | 'forbidden' }
  | { show: 'redirect'; to: string; returnTo?: string }

// The routes someone can be returned to, written exactly. Nothing is decoded or normalised:
// a path that is not already in this form is not used.
const RETURN_PATHS = ROUTES.filter((route) => route.path !== '*' && route.access !== 'signed-out').map(
  (route) => new RegExp(`^${route.path.replace(':id', '[1-9]\\d{0,14}')}$`),
)
/** Plain filters such as ?status=in_progress&page=2. No encoding, so nothing can hide in it. */
const RETURN_QUERY = /^[a-z_]+=[A-Za-z0-9_]*(&[a-z_]+=[A-Za-z0-9_]*)*$/

/** A known page of this application with plain filters, or the dashboard. */
export function safeReturnTo(value: unknown): string {
  if (typeof value !== 'string' || value.length > 200) return '/'
  const mark = value.indexOf('?')
  const path = mark < 0 ? value : value.slice(0, mark)
  if (mark >= 0 && !RETURN_QUERY.test(value.slice(mark + 1))) return '/'
  return RETURN_PATHS.some((known) => known.test(path)) ? value : '/'
}

export function decide(
  session: SessionState,
  access: Access,
  location: { pathname: string; search: string },
  returnTo?: unknown,
): Decision {
  switch (session.status) {
    case 'loading':
      return { show: 'loading' }
    case 'unreachable':
      return { show: 'unreachable' }
    case 'signed-out':
      if (access === 'signed-out') return { show: 'page' }
      return {
        show: 'redirect',
        to: '/login',
        // After signing out on purpose, the next account does not return to this one's page.
        returnTo:
          session.reason === 'signed-out' ? undefined : safeReturnTo(location.pathname + location.search),
      }
    case 'must-change-password':
      return location.pathname === '/change-password'
        ? { show: 'page' }
        : { show: 'redirect', to: '/change-password' }
    case 'ready':
      if (access === 'signed-out') return { show: 'redirect', to: safeReturnTo(returnTo) }
      if (access === 'account' || access.includes(session.user.role)) return { show: 'page' }
      return { show: 'forbidden' }
  }
}
