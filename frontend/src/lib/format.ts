// How values are written on screen.

import type { Priority, Role, TicketStatus } from '../api/types.ts'

export const STATUSES: readonly TicketStatus[] = ['open', 'in_progress', 'resolved', 'closed']
export const PRIORITIES: readonly Priority[] = ['low', 'medium', 'high', 'urgent']

export const STATUS_LABEL: Record<TicketStatus, string> = {
  open: 'Open',
  in_progress: 'In progress',
  resolved: 'Resolved',
  closed: 'Closed',
}

export const PRIORITY_LABEL: Record<Priority, string> = {
  low: 'Low',
  medium: 'Medium',
  high: 'High',
  urgent: 'Urgent',
}

export const ROLE_LABEL: Record<Role, string> = {
  employee: 'Employee',
  it_support: 'IT support',
  admin: 'Administrator',
}

const DATE_TIME = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short' })

export const dateTime = (value: string) => DATE_TIME.format(new Date(value))

export function initials(name: string): string {
  const words = name.trim().split(/\s+/)
  const first = [...(words[0] ?? '')][0] ?? '?'
  const last = words.length > 1 ? [...words[words.length - 1]][0] : ''
  return (first + last).toUpperCase()
}

const ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789'

/** A temporary password for an administrator to hand over: 16 characters, no look-alikes. */
export function temporaryPassword(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  return Array.from(bytes, (byte) => ALPHABET[byte % ALPHABET.length]).join('')
}

export function passwordProblem(value: string): string | undefined {
  const length = [...value].length
  return length < 12 || length > 128 ? 'Use 12 to 128 characters' : undefined
}
