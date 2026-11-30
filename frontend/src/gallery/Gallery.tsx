import { useEffect, useState } from 'react'
import type { Priority, TicketStatus } from '../api/types.ts'
import { Button } from '../components/Button.tsx'
import { ConfirmDialog } from '../components/Dialog.tsx'
import { Pagination, PriorityBadge, ResponsiveTable, StatCard, StatusBadge } from '../components/data.tsx'
import { Alert, EmptyState, ErrorState, ErrorSummary, Skeleton, type Problem } from '../components/feedback.tsx'
import { FenceContext } from '../components/fence.ts'
import { PasswordField, SelectField, TextArea, TextField } from '../components/fields.tsx'

const STATUSES: TicketStatus[] = ['open', 'in_progress', 'resolved', 'closed']
const PRIORITIES: Priority[] = ['low', 'medium', 'high', 'urgent']

const ROWS = [
  { id: 24, title: 'Laptop cannot join Wi-Fi', status: 'open' as const, priority: 'medium' as const },
  { id: 23, title: 'Shared printer offline'.repeat(4), status: 'in_progress' as const, priority: 'high' as const },
]

export function Gallery() {
  const [note, setNote] = useState('')
  const [problems, setProblems] = useState<Problem[]>([])
  const [dialog, setDialog] = useState(false)
  const [page, setPage] = useState(1)
  const [fenced, setFenced] = useState(false)

  // There is no session here: tests raise the fence that the application raises around a page.
  useEffect(() => {
    const fence = (event: Event) => setFenced((event as CustomEvent<boolean>).detail)
    window.addEventListener('gallery:fence', fence)
    return () => window.removeEventListener('gallery:fence', fence)
  }, [])

  return (
    <main className="mx-auto max-w-[72rem] space-y-8 px-4 py-6">
      <h1 className="text-2xl font-bold">Component gallery</h1>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Form</h2>
        <ErrorSummary problems={problems} />
        <form
          noValidate
          className="max-w-md space-y-4"
          onSubmit={(event) => {
            event.preventDefault()
            setProblems([{ control: 'example-title', message: 'Enter a title' }])
          }}
        >
          <TextField id="example-title" label="Title" hint="5–150 characters" error={problems[0]?.message} />
          <PasswordField label="Password" autoComplete="current-password" />
          <SelectField
            label="Priority"
            options={PRIORITIES.map((value) => ({ value, label: value }))}
            defaultValue="medium"
          />
          <TextArea label="Note" value={note} onChange={setNote} maximum={10} />
          <div className="flex flex-wrap gap-2">
            <Button type="submit">Check</Button>
            <Button variant="secondary" onClick={() => setProblems([])}>
              Clear
            </Button>
            <Button variant="danger" onClick={() => setDialog(true)}>
              Deactivate
            </Button>
            <Button busy>Saving</Button>
          </div>
        </form>
        <FenceContext value={fenced}>
          <ConfirmDialog
            title="Deactivate account"
            open={dialog}
            confirmLabel="Deactivate account"
            danger
            onCancel={() => setDialog(false)}
            onConfirm={() => setDialog(false)}
          >
            <p>The account is signed out.</p>
          </ConfirmDialog>
        </FenceContext>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">Records</h2>
        <p className="flex flex-wrap gap-2">
          {STATUSES.map((status) => (
            <StatusBadge key={status} status={status} />
          ))}
          {PRIORITIES.map((priority) => (
            <PriorityBadge key={priority} priority={priority} />
          ))}
        </p>
        <ResponsiveTable
          caption="Example tickets"
          rows={ROWS}
          rowKey={(row) => row.id}
          columns={[
            { heading: 'No.', cell: (row) => `#${row.id}` },
            { heading: 'Title', cell: (row) => <span dir="auto">{row.title}</span> },
            { heading: 'Status', cell: (row) => <StatusBadge status={row.status} /> },
            { heading: 'Priority', cell: (row) => <PriorityBadge priority={row.priority} /> },
          ]}
        />
        <Pagination page={page} pageSize={20} total={24} onPage={setPage} />
        <div className="grid gap-3 sm:grid-cols-4">
          <StatCard label="Open" value={9} />
          <StatCard label="In progress" value={6} />
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="text-lg font-semibold">States</h2>
        <Alert tone="info">Saved.</Alert>
        <ErrorState message="Something went wrong." onRetry={() => undefined} />
        <EmptyState title="No tickets match these filters">
          <Button variant="secondary">Clear filters</Button>
        </EmptyState>
        <Skeleton />
      </section>
    </main>
  )
}
