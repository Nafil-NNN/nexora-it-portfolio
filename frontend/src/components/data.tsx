// Showing records: badges, a table that becomes cards on narrow screens, paging and counts.
// Status and priority are always words; colour only supports them.

import type { ReactNode } from 'react'
import type { Priority, TicketStatus } from '../api/types.ts'
import { Button } from './Button.tsx'
import { CountUp } from './CountUp.tsx'

const BADGE = 'inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-semibold whitespace-nowrap'

const STATUS: Record<TicketStatus, [string, string]> = {
  open: ['Open', 'bg-open-tint text-open-ink'],
  in_progress: ['In progress', 'bg-progress-tint text-progress-ink'],
  resolved: ['Resolved', 'bg-resolved-tint text-resolved-ink'],
  closed: ['Closed', 'bg-closed-tint text-closed-ink'],
}

const PRIORITY: Record<Priority, [string, string]> = {
  urgent: ['Urgent', 'bg-urgent-tint text-urgent-ink'],
  high: ['High', 'bg-high-tint text-high-ink'],
  medium: ['Medium', 'bg-closed-tint text-closed-ink'],
  low: ['Low', 'bg-closed-tint text-closed-ink'],
}

export function StatusBadge({ status }: { status: TicketStatus }) {
  const [label, colours] = STATUS[status]
  return (
    <span className={`${BADGE} ${colours}`}>
      <span aria-hidden="true" className="size-1.5 rounded-full bg-current" />
      {label}
    </span>
  )
}

export function PriorityBadge({ priority }: { priority: Priority }) {
  const [label, colours] = PRIORITY[priority]
  return (
    <span className={`${BADGE} ${colours}`}>
      <span className="sr-only">Priority: </span>
      {label}
    </span>
  )
}

export interface Column<Row> {
  heading: string
  cell: (row: Row) => ReactNode
}

/** A real table from 640 px up; below that, a list of cards with the same content. */
export function ResponsiveTable<Row>({
  caption,
  columns,
  rows,
  rowKey,
}: {
  caption: string
  columns: readonly Column<Row>[]
  rows: readonly Row[]
  rowKey: (row: Row) => string | number
}) {
  return (
    <>
      {/* Columns that cannot shrink scroll inside the card, never the page. */}
      <div className="card rise hidden overflow-x-auto sm:block">
        <table className="w-full border-separate border-spacing-0 text-left text-sm">
          <caption className="sr-only">{caption}</caption>
          <thead>
            <tr className="bg-subtle">
              {columns.map((column) => (
                <th key={column.heading} scope="col" className="text-muted border-line border-b px-4 py-3 text-xs font-semibold tracking-wide uppercase">
                  {column.heading}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={rowKey(row)} className="row-accent hover:bg-primary-tint/50">
                {columns.map((column) => (
                  <td key={column.heading} className="border-line border-b px-4 py-3 align-middle break-words">
                    {column.cell(row)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <ul aria-label={caption} className="stagger space-y-2 sm:hidden">
        {rows.map((row) => (
          <li key={rowKey(row)} className="card p-4">
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
              {columns.map((column) => (
                <div key={column.heading} className="contents">
                  <dt className="text-muted">{column.heading}</dt>
                  <dd className="min-w-0 break-words">{column.cell(row)}</dd>
                </div>
              ))}
            </dl>
          </li>
        ))}
      </ul>
    </>
  )
}

export function Pagination({
  page,
  pageSize,
  total,
  onPage,
}: {
  page: number
  pageSize: number
  total: number
  onPage: (page: number) => void
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  return (
    <nav aria-label="Pages" className="flex items-center justify-center gap-3">
      <Button variant="secondary" disabled={page <= 1} onClick={() => onPage(page - 1)}>
        Previous
      </Button>
      <span aria-live="polite">
        Page {page} of {pages}
      </span>
      <Button variant="secondary" disabled={page >= pages} onClick={() => onPage(page + 1)}>
        Next
      </Button>
    </nav>
  )
}

export function StatCard({
  label,
  value,
  icon,
  accent = 'bg-primary-tint text-primary',
  children,
}: {
  label: string
  value: number
  icon?: ReactNode
  accent?: string
  children?: ReactNode
}) {
  return (
    <div className="card lift group p-5">
      <div className="flex items-center justify-between gap-3">
        <p className="text-muted text-sm font-semibold">{label}</p>
        {icon && (
          <span className={`rounded-control p-2 transition-[scale,rotate] duration-200 group-hover:scale-110 group-hover:-rotate-6 ${accent}`}>
            {icon}
          </span>
        )}
      </div>
      <p className="font-display mt-2 text-3xl font-bold tabular-nums">
        <CountUp value={value} />
      </p>
      {children}
    </div>
  )
}
