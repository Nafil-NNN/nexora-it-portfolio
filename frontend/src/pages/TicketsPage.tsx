import { Link, useSearchParams } from 'react-router'
import * as api from '../api/operations.ts'
import type { Priority, SessionUser, TicketStatus } from '../api/types.ts'
import { buttonClass } from '../components/buttonClass.ts'
import { Pagination, PriorityBadge, ResponsiveTable, StatusBadge } from '../components/data.tsx'
import { EmptyState } from '../components/feedback.tsx'
import { SelectField } from '../components/fields.tsx'
import { PlusIcon } from '../components/icons.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { ResourceView } from '../components/ResourceView.tsx'
import { useResource } from '../data/useResource.ts'
import { dateTime, PRIORITIES, PRIORITY_LABEL, STATUSES, STATUS_LABEL } from '../lib/format.ts'

const PAGE_SIZE = 10

export function TicketsPage({ user }: { user: SessionUser }) {
  const [params, setParams] = useSearchParams()
  const status = STATUSES.find((value) => value === params.get('status'))
  const priority = PRIORITIES.find((value) => value === params.get('priority'))
  const wanted = Number(params.get('page'))
  const page = Number.isSafeInteger(wanted) && wanted > 0 && wanted <= 1_000_000 ? wanted : 1
  const resource = useResource(`tickets:${status}:${priority}:${page}`, (get) =>
    get(api.listTickets({ status, priority, page, page_size: PAGE_SIZE })),
  )

  function show(next: { status?: TicketStatus; priority?: Priority; page?: number }) {
    const values = { status, priority, ...next }
    const search = new URLSearchParams()
    if (values.status) search.set('status', values.status)
    if (values.priority) search.set('priority', values.priority)
    if (values.page && values.page > 1) search.set('page', String(values.page))
    setParams(search)
  }

  return (
    <>
      <PageHeader
        title="Tickets"
        description={
          user.role === 'employee'
            ? 'Requests you have raised.'
            : user.role === 'it_support'
              ? 'Work assigned to you.'
              : 'Every request in the service desk.'
        }
        actions={
          user.role === 'employee' && (
            <Link to="/tickets/new" className={buttonClass()}>
              <PlusIcon className="size-4" />
              New ticket
            </Link>
          )
        }
      />
      <div className="card grid gap-4 p-4 sm:grid-cols-[14rem_14rem]">
        <SelectField
          label="Status"
          value={status ?? ''}
          onChange={(event) => show({ status: (event.target.value || undefined) as TicketStatus | undefined })}
          options={[{ value: '', label: 'Any status' }, ...STATUSES.map((v) => ({ value: v, label: STATUS_LABEL[v] }))]}
        />
        <SelectField
          label="Priority"
          value={priority ?? ''}
          onChange={(event) => show({ priority: (event.target.value || undefined) as Priority | undefined })}
          options={[
            { value: '', label: 'Any priority' },
            ...PRIORITIES.map((v) => ({ value: v, label: PRIORITY_LABEL[v] })),
          ]}
        />
      </div>
      <ResourceView resource={resource}>
        {(list) =>
          list.items.length === 0 ? (
            <EmptyState title={status || priority || page > 1 ? 'Nothing matches these filters' : 'No tickets yet'}>
              {(status || priority || page > 1) && (
                <button type="button" className={buttonClass('secondary')} onClick={() => setParams({})}>
                  Clear filters
                </button>
              )}
            </EmptyState>
          ) : (
            <div className="space-y-4">
              <p className="text-muted text-sm" aria-live="polite">
                {list.total} {list.total === 1 ? 'result' : 'results'}
              </p>
              <ResponsiveTable
                caption="Ticket list"
                rows={list.items}
                rowKey={(ticket) => ticket.id}
                columns={[
                  {
                    heading: 'Request',
                    cell: (ticket) => (
                      <Link to={`/tickets/${ticket.id}`} className="text-primary font-semibold hover:underline" dir="auto">
                        <span className="text-muted mr-2 tabular-nums">#{ticket.id}</span>
                        {ticket.title}
                      </Link>
                    ),
                  },
                  { heading: 'Status', cell: (ticket) => <StatusBadge status={ticket.status} /> },
                  { heading: 'Priority', cell: (ticket) => <PriorityBadge priority={ticket.priority} /> },
                  { heading: 'Requester', cell: (ticket) => ticket.requester.full_name },
                  {
                    heading: 'Assignee',
                    cell: (ticket) => ticket.assignee?.full_name ?? <span className="text-muted">Unassigned</span>,
                  },
                  { heading: 'Updated', cell: (ticket) => dateTime(ticket.updated_at) },
                ]}
              />
              <Pagination
                page={list.page}
                pageSize={list.page_size}
                total={list.total}
                onPage={(next) => show({ page: next })}
              />
            </div>
          )
        }
      </ResourceView>
    </>
  )
}
