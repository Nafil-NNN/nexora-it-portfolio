// Runtime checks of success answers: the values and nullability of everything a screen reads.

import type * as T from './types.ts'
import type { Role, SignedIn } from './types.ts'

const ROLES: readonly Role[] = ['employee', 'it_support', 'admin']
const STATUSES: readonly T.TicketStatus[] = ['open', 'in_progress', 'resolved', 'closed']
const PRIORITIES: readonly T.Priority[] = ['low', 'medium', 'high', 'urgent']

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

const isText = (value: unknown) => typeof value === 'string' && value !== ''

export function isSignedIn(value: unknown): value is SignedIn {
  if (!isObject(value) || !isObject(value.user)) return false
  const { user, csrf_token: token, session_ref: reference } = value
  return (
    Number.isSafeInteger(user.id) &&
    (user.id as number) > 0 &&
    isText(user.email) &&
    isText(user.full_name) &&
    ROLES.includes(user.role as Role) &&
    typeof user.must_change_password === 'boolean' &&
    // Sent back as a header, so visible ASCII only.
    typeof token === 'string' &&
    /^[\x21-\x7e]+$/.test(token) &&
    // 32 bytes as unpadded base64url; also sent back as a header.
    typeof reference === 'string' &&
    /^[A-Za-z0-9_-]{43}$/.test(reference)
  )
}

export const isDemoAccounts = (value: unknown): value is T.DemoAccounts =>
  isObject(value) &&
  Array.isArray(value.accounts) &&
  value.accounts.every(
    (account: unknown) =>
      isObject(account) && ROLES.includes(account.role as Role) && isText(account.full_name),
  )

const isCount = (value: unknown) => Number.isSafeInteger(value) && (value as number) >= 0
const isId = (value: unknown) => Number.isSafeInteger(value) && (value as number) > 0
const isString = (value: unknown) => typeof value === 'string'
const isTime = (value: unknown) => typeof value === 'string' && !Number.isNaN(Date.parse(value))
const isTimeOrNull = (value: unknown) => value === null || isTime(value)
const oneOf = (values: readonly string[], value: unknown) => values.includes(value as string)

const isPerson = (value: unknown) => isObject(value) && isId(value.id) && isString(value.full_name)

export const isTicket = (value: unknown): value is T.Ticket =>
  isObject(value) &&
  isId(value.id) &&
  isString(value.title) &&
  isString(value.description) &&
  oneOf(PRIORITIES, value.priority) &&
  oneOf(STATUSES, value.status) &&
  isPerson(value.requester) &&
  (value.assignee === null || isPerson(value.assignee)) &&
  isId(value.version) &&
  isTime(value.created_at) &&
  isTime(value.updated_at) &&
  isTimeOrNull(value.resolved_at) &&
  isTimeOrNull(value.closed_at)

export const isAccount = (value: unknown): value is T.Account =>
  isObject(value) &&
  isId(value.id) &&
  isString(value.email) &&
  isString(value.full_name) &&
  oneOf(ROLES, value.role) &&
  typeof value.is_active === 'boolean' &&
  typeof value.must_change_password === 'boolean'

export const isPageOf = (item: (value: unknown) => boolean) => (value: unknown) =>
  isObject(value) &&
  Array.isArray(value.items) &&
  value.items.every(item) &&
  isId(value.page) &&
  isId(value.page_size) &&
  isCount(value.total)

export const isDashboard = (value: unknown): value is T.Dashboard => {
  if (!isObject(value) || !isObject(value.by_status)) return false
  const counts = value.by_status
  return (
    STATUSES.every((status) => isCount(counts[status])) &&
    isCount(value.total) &&
    (value.unassigned === undefined || isCount(value.unassigned))
  )
}
