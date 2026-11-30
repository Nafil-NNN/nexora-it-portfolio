import { Link } from 'react-router'
import * as api from '../api/operations.ts'
import type { Priority, SessionUser } from '../api/types.ts'
import { buttonClass } from '../components/buttonClass.ts'
import { PriorityBars, StatusDonut } from '../components/charts.tsx'
import { PriorityBadge, StatCard, StatusBadge } from '../components/data.tsx'
import { EmptyState } from '../components/feedback.tsx'
import {
  AlertIcon,
  ArchiveIcon,
  ArrowRightIcon,
  CheckCircleIcon,
  ClockIcon,
  InboxIcon,
  PlusIcon,
  RefreshIcon,
} from '../components/icons.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { ResourceView } from '../components/ResourceView.tsx'
import { useResource, type Get } from '../data/useResource.ts'
import { dateTime, PRIORITIES } from '../lib/format.ts'

const SCOPE = {
  employee: 'Tickets you have raised',
  it_support: 'Tickets assigned to you',
  admin: 'Every ticket in the service desk',
}

async function load(get: Get) {
  const [summary, recent, ...totals] = await Promise.all([
    get(api.getDashboard()),
    get(api.listTickets({ page_size: 5 })),
    // The API has no count by priority; the total of a one-item page is one.
    ...PRIORITIES.map((priority) => get(api.listTickets({ priority, page_size: 1 }))),
  ])
  const byPriority = Object.fromEntries(
    PRIORITIES.map((priority, index) => [priority, totals[index].total]),
  ) as Record<Priority, number>
  return { summary, recent: recent.items, byPriority }
}

export function DashboardPage({ user }: { user: SessionUser }) {
  const resource = useResource('dashboard', load)
  const firstName = user.full_name.split(/\s+/)[0]

  return (
    <>
      <PageHeader
        title="Dashboard"
        description={`Welcome back, ${firstName}. ${SCOPE[user.role]}.`}
        actions={
          <>
            <button type="button" className={buttonClass('secondary')} onClick={resource.reload}>
              <RefreshIcon className="size-4" />
              Refresh
            </button>
            {user.role === 'employee' && (
              <Link to="/tickets/new" className={buttonClass()}>
                <PlusIcon className="size-4" />
                New ticket
              </Link>
            )}
          </>
        }
      />
      <ResourceView resource={resource}>
        {({ summary, recent, byPriority }) => (
          <div className="stagger space-y-6">
            <div className="stagger grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
              <StatCard
                label="Open"
                value={summary.by_status.open}
                icon={<InboxIcon />}
                accent="bg-open-tint text-open-ink"
              />
              <StatCard
                label="In progress"
                value={summary.by_status.in_progress}
                icon={<ClockIcon />}
                accent="bg-progress-tint text-progress-ink"
              />
              <StatCard
                label="Resolved"
                value={summary.by_status.resolved}
                icon={<CheckCircleIcon />}
                accent="bg-resolved-tint text-resolved-ink"
              />
              <StatCard
                label="Closed"
                value={summary.by_status.closed}
                icon={<ArchiveIcon />}
                accent="bg-closed-tint text-closed-ink"
              />
            </div>

            {summary.unassigned !== undefined && summary.unassigned > 0 && (
              <div className="rounded-card bg-progress-tint text-progress-ink flex flex-wrap items-center gap-3 px-5 py-4">
                <AlertIcon />
                <p className="font-semibold">
                  {summary.unassigned} open {summary.unassigned === 1 ? 'ticket has' : 'tickets have'} no one
                  assigned.
                </p>
                <Link to="/tickets?status=open" className="ml-auto font-semibold underline">
                  Review open work
                </Link>
              </div>
            )}

            <div className="grid gap-6 xl:grid-cols-[3fr_2fr]">
              <section className="card p-6">
                <h2 className="mb-5 text-lg font-semibold">Status distribution</h2>
                <StatusDonut counts={summary.by_status} total={summary.total} />
              </section>
              <section className="card p-6">
                <h2 className="mb-1 text-lg font-semibold">Priority mix</h2>
                <p className="text-muted mb-5 text-sm">All statuses, closed included.</p>
                <PriorityBars counts={byPriority} />
              </section>
            </div>

            <section className="card overflow-hidden">
              <div className="flex flex-wrap items-center justify-between gap-2 px-6 py-4">
                <h2 className="text-lg font-semibold">Newest requests</h2>
                <Link to="/tickets" className="text-primary inline-flex items-center gap-1 text-sm font-semibold">
                  View all
                  <ArrowRightIcon className="size-4" />
                </Link>
              </div>
              {recent.length === 0 ? (
                <div className="px-6 pb-6">
                  <EmptyState title="Nothing here yet" />
                </div>
              ) : (
                <ul className="stagger divide-line border-line divide-y border-t">
                  {recent.map((ticket) => (
                    <li key={ticket.id}>
                      <Link
                        to={`/tickets/${ticket.id}`}
                        className="row-accent hover:bg-primary-tint/50 flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3.5"
                      >
                        <span className="text-muted w-12 text-sm font-semibold tabular-nums">#{ticket.id}</span>
                        <span className="min-w-0 flex-1 basis-56">
                          <span className="block font-semibold break-words" dir="auto">
                            {ticket.title}
                          </span>
                          <span className="text-muted block text-xs">
                            {ticket.requester.full_name} · {dateTime(ticket.created_at)}
                          </span>
                        </span>
                        <PriorityBadge priority={ticket.priority} />
                        <StatusBadge status={ticket.status} />
                      </Link>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        )}
      </ResourceView>
    </>
  )
}
