// Which status changes to offer. This only decides what is shown: the API decides what is
// allowed, and is asked again for every change.

import type { Role, Ticket, TicketStatus } from '../api/types.ts'

export interface Step {
  to: TicketStatus
  label: string
  /** A reason or resolution note must be given. */
  noteRequired: boolean
  danger?: boolean
}

const STAFF: readonly Role[] = ['it_support', 'admin']
const ADMIN: readonly Role[] = ['admin']

const RULES: Record<TicketStatus, (Step & { who: readonly Role[] })[]> = {
  open: [
    { to: 'in_progress', label: 'Start work', noteRequired: false, who: STAFF },
    { to: 'closed', label: 'Cancel ticket', noteRequired: true, danger: true, who: ADMIN },
  ],
  in_progress: [{ to: 'resolved', label: 'Resolve', noteRequired: true, who: STAFF }],
  resolved: [
    { to: 'closed', label: 'Close ticket', noteRequired: false, who: ADMIN },
    { to: 'in_progress', label: 'Reopen', noteRequired: true, who: STAFF },
  ],
  closed: [{ to: 'open', label: 'Reopen', noteRequired: true, who: ADMIN }],
}

export const stepsFor = (role: Role, ticket: Ticket): Step[] =>
  RULES[ticket.status].filter((step) => step.who.includes(role))

/** Work cannot start or restart without someone assigned. */
export const needsAssignee = (step: Step, ticket: Ticket) =>
  step.to === 'in_progress' && ticket.assignee === null
