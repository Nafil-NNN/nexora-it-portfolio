// Two charts, drawn as SVG and boxes. Every value is also written next to its mark, so nothing
// depends on colour or on pointing.

import type { Priority, TicketStatus } from '../api/types.ts'
import { PRIORITIES, PRIORITY_LABEL, STATUSES, STATUS_LABEL } from '../lib/format.ts'
import { CountUp } from './CountUp.tsx'

const STATUS_FILL: Record<TicketStatus, string> = {
  open: 'var(--color-chart-open)',
  in_progress: 'var(--color-chart-progress)',
  resolved: 'var(--color-chart-resolved)',
  closed: 'var(--color-chart-closed)',
}

const RADIUS = 60
const CIRCUMFERENCE = 2 * Math.PI * RADIUS
/** The surface showing between two segments, in the drawing's units. */
const GAP = 2.5

const percent = (value: number, total: number) => (total === 0 ? 0 : Math.round((value / total) * 100))

/** Part of a whole: tickets by status, with the total in the middle. */
export function StatusDonut({ counts, total }: { counts: Record<TicketStatus, number>; total: number }) {
  const shown = STATUSES.filter((status) => counts[status] > 0)
  const lengths = shown.map((status) => (counts[status] / Math.max(total, 1)) * CIRCUMFERENCE)
  return (
    <div className="flex flex-wrap items-center justify-center gap-8">
      <div className="relative size-44">
        <svg viewBox="0 0 160 160" aria-hidden="true" className="size-full -rotate-90">
          <circle cx="80" cy="80" r={RADIUS} fill="none" stroke="var(--color-subtle)" strokeWidth="18" />
          {shown.map((status, index) => (
            <circle
              key={status}
              cx="80"
              cy="80"
              r={RADIUS}
              fill="none"
              stroke={STATUS_FILL[status]}
              strokeWidth="18"
              strokeDasharray={`${Math.max(lengths[index] - (shown.length > 1 ? GAP : 0), 0.5)} ${CIRCUMFERENCE}`}
              strokeDashoffset={-lengths.slice(0, index).reduce((sum, length) => sum + length, 0)}
              className="donut-segment transition-[stroke-width] hover:[stroke-width:22px]"
            >
              <title>{`${STATUS_LABEL[status]}: ${counts[status]} (${percent(counts[status], total)}%)`}</title>
            </circle>
          ))}
        </svg>
        <div className="pointer-events-none absolute inset-0 grid place-content-center text-center">
          <p className="font-display text-3xl font-bold tabular-nums">
            <CountUp value={total} />
          </p>
          <p className="text-muted text-xs font-semibold">in total</p>
        </div>
      </div>
      <ul className="stagger min-w-48 flex-1 space-y-1">
        {STATUSES.map((status) => (
          <li key={status} className="border-line flex items-center gap-3 border-b py-2 text-sm last:border-0">
            <span aria-hidden="true" className="size-3 rounded-[4px]" style={{ background: STATUS_FILL[status] }} />
            <span className="font-medium">{STATUS_LABEL[status]}</span>
            <span className="ml-auto font-semibold tabular-nums">{counts[status]}</span>
            <span className="text-muted w-11 text-right tabular-nums">{percent(counts[status], total)}%</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** One hue, darker for more urgent: an order, not four separate things. */
const PRIORITY_FILL: Record<Priority, string> = {
  low: '#818cf8',
  medium: '#6366f1',
  high: '#4338ca',
  urgent: '#312e81',
}

export function PriorityBars({ counts }: { counts: Record<Priority, number> }) {
  const largest = Math.max(1, ...PRIORITIES.map((priority) => counts[priority]))
  return (
    <ul className="stagger space-y-4">
      {[...PRIORITIES].reverse().map((priority) => (
        <li key={priority} className="grid grid-cols-[4.5rem_1fr_2.5rem] items-center gap-3 text-sm">
          <span className="font-medium">{PRIORITY_LABEL[priority]}</span>
          <span aria-hidden="true" className="bg-subtle h-3 rounded-[4px]">
            <span
              className="grow-x block h-full rounded-r-[4px]"
              title={`${PRIORITY_LABEL[priority]}: ${counts[priority]}`}
              style={{ width: `${(counts[priority] / largest) * 100}%`, background: PRIORITY_FILL[priority] }}
            />
          </span>
          <span className="text-right font-semibold tabular-nums">{counts[priority]}</span>
        </li>
      ))}
    </ul>
  )
}
