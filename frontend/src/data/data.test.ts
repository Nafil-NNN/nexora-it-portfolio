// The rules of data on screen, the checks of what is read, and which actions are offered.

import { describe, expect, it } from 'vitest'
import { ApiError } from '../api/errors.ts'
import type { Role, Ticket, TicketStatus } from '../api/types.ts'
import { isAccount, isDashboard, isPageOf, isTicket } from '../api/validate.ts'
import { initials, passwordProblem, temporaryPassword } from '../lib/format.ts'
import { needsAssignee, stepsFor } from '../lib/workflow.ts'
import { StaleError } from '../session/stale.ts'
import { problemOf } from './problem.ts'
import { viewOf, type Anchor } from './resource.ts'

const ticket: Ticket = {
  id: 1,
  title: 'Printer offline',
  description: 'It stopped this morning.',
  priority: 'high',
  status: 'open',
  requester: { id: 5, full_name: 'Requester' },
  assignee: null,
  version: 1,
  created_at: '2026-11-30T00:00:00Z',
  updated_at: '2026-11-30T00:00:00Z',
  resolved_at: null,
  closed_at: null,
}
const account = {
  id: 2,
  email: 'a@example.com',
  full_name: 'A',
  role: 'admin',
  is_active: true,
  must_change_password: false,
}

describe('data on screen', () => {
  const anchor: Anchor = { key: 'a', epoch: 1, attempt: 0 }
  const result = { key: 'a', epoch: 1, data: 'mine' }

  it('is shown for the session it was read under', () => {
    expect(viewOf(anchor, 1, null)).toEqual({ status: 'loading', previous: undefined })
    expect(viewOf(anchor, 1, result)).toEqual({ status: 'ready', data: 'mine' })
  })

  it('is never shown under a later session', () => {
    expect(viewOf(anchor, 2, result)).toEqual({ status: 'stale' })
  })

  it('drops an answer of an earlier session after the user asks again', () => {
    const again = { ...anchor, epoch: 2, attempt: 1 }
    expect(viewOf(again, 2, result)).toEqual({ status: 'loading', previous: undefined })
  })

  it('keeps the earlier answer of the same session only while something else is read', () => {
    expect(viewOf({ ...anchor, key: 'b' }, 1, result)).toEqual({ status: 'loading', previous: 'mine' })
  })

  it('says a failure', () => {
    const error = new Error('no')
    expect(viewOf(anchor, 1, { key: 'a', epoch: 1, error })).toEqual({ status: 'error', error })
  })
})

describe('what is said about a change', () => {
  it('claims nothing about an answer that no longer applies', () => {
    expect(problemOf(new StaleError(false))).toBeNull()
    expect(problemOf(new StaleError(true))?.message).toContain('may or may not have been saved')
  })

  it('passes on the refusal and its fields', () => {
    const error = new ApiError({
      code: 'VALIDATION_ERROR',
      message: 'Request is invalid',
      status: 422,
      fields: [{ field: 'title', message: 'Too short' }],
    })
    expect(problemOf(error)).toMatchObject({ code: 'VALIDATION_ERROR', fields: [{ field: 'title' }] })
  })
})

describe('checks of what is read', () => {
  const counts = { open: 1, in_progress: 0, resolved: 0, closed: 0 }

  it('takes what the API documents', () => {
    expect(isTicket(ticket)).toBe(true)
    expect(isTicket({ ...ticket, assignee: { id: 3, full_name: 'S' } })).toBe(true)
    expect(isAccount(account)).toBe(true)
    expect(isPageOf(isTicket)({ items: [ticket], page: 1, page_size: 20, total: 1 })).toBe(true)
    expect(isDashboard({ by_status: counts, total: 1 })).toBe(true)
    expect(isDashboard({ by_status: counts, total: 1, unassigned: 0 })).toBe(true)
  })

  it.each([
    ['an unknown status', { ...ticket, status: 'lost' }],
    ['no assignee field', { ...ticket, assignee: undefined }],
    ['a time that is not one', { ...ticket, created_at: 'soon' }],
    ['a missing requester', { ...ticket, requester: null }],
  ])('refuses a ticket with %s', (_name, body) => {
    expect(isTicket(body)).toBe(false)
  })

  it('refuses bad accounts, pages and counts', () => {
    expect(isAccount({ ...account, role: 'owner' })).toBe(false)
    expect(isAccount({ ...account, is_active: 'yes' })).toBe(false)
    expect(isPageOf(isTicket)({ items: [account], page: 1, page_size: 20, total: 1 })).toBe(false)
    expect(isPageOf(isTicket)({ items: [], page: 0, page_size: 20, total: 0 })).toBe(false)
    expect(isDashboard({ by_status: { ...counts, open: -1 }, total: 0 })).toBe(false)
  })
})

describe('offered actions', () => {
  const offered = (role: Role, status: TicketStatus) =>
    stepsFor(role, { ...ticket, status }).map((step) => step.to)

  it('follows the documented transitions', () => {
    expect(offered('admin', 'open')).toEqual(['in_progress', 'closed'])
    expect(offered('it_support', 'open')).toEqual(['in_progress'])
    expect(offered('it_support', 'in_progress')).toEqual(['resolved'])
    expect(offered('admin', 'resolved')).toEqual(['closed', 'in_progress'])
    expect(offered('it_support', 'resolved')).toEqual(['in_progress'])
    expect(offered('admin', 'closed')).toEqual(['open'])
    expect(offered('it_support', 'closed')).toEqual([])
    for (const status of ['open', 'in_progress', 'resolved', 'closed'] as const) {
      expect(offered('employee', status)).toEqual([])
    }
  })

  it('does not start work that nobody is assigned to', () => {
    const [start] = stepsFor('admin', ticket)
    expect(needsAssignee(start, ticket)).toBe(true)
    expect(needsAssignee(start, { ...ticket, assignee: { id: 3, full_name: 'S' } })).toBe(false)
  })
})

describe('writing values', () => {
  it('generates temporary passwords the API accepts', () => {
    const made = new Set(Array.from({ length: 20 }, temporaryPassword))
    expect(made.size).toBe(20)
    for (const value of made) expect(passwordProblem(value)).toBeUndefined()
    expect(passwordProblem('short')).toBeDefined()
    expect(passwordProblem('x'.repeat(129))).toBeDefined()
  })

  it('makes initials', () => {
    expect([initials('Aina Demo'), initials('mei'), initials('  ')]).toEqual(['AD', 'M', '?'])
  })
})
