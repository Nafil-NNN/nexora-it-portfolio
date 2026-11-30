import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import * as api from '../api/operations.ts'
import type { Account, SessionUser, Ticket, TicketStatus } from '../api/types.ts'
import { Button } from '../components/Button.tsx'
import { PriorityBadge, StatusBadge } from '../components/data.tsx'
import { Dialog } from '../components/Dialog.tsx'
import { DialogDismiss } from '../components/DialogDismiss.tsx'
import { Alert } from '../components/feedback.tsx'
import { SelectField, TextArea } from '../components/fields.tsx'
import { ArrowLeftIcon, CheckIcon, RefreshIcon } from '../components/icons.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { ResourceView } from '../components/ResourceView.tsx'
import { useAction } from '../data/useAction.ts'
import { useResource, type Get } from '../data/useResource.ts'
import { dateTime, STATUSES, STATUS_LABEL } from '../lib/format.ts'
import { characterCount } from '../lib/text.ts'
import { needsAssignee, stepsFor, type Step } from '../lib/workflow.ts'

interface Data {
  ticket: Ticket
  /** Active IT support, for administrators only. */
  support: Account[]
}

function Progress({ status }: { status: TicketStatus }) {
  const reached = STATUSES.indexOf(status)
  return (
    <ol className="grid grid-cols-4 gap-2">
      {STATUSES.map((step, index) => (
        <li key={step} aria-current={step === status ? 'step' : undefined} className="space-y-2">
          <span
            aria-hidden="true"
            className={`block h-1.5 rounded-full ${index <= reached ? 'bg-primary grow-x' : 'bg-closed-tint'}`}
            style={{ animationDelay: `${index * 160}ms` }}
          />
          <span className={`flex items-center gap-1 text-xs font-semibold ${step === status ? '' : 'text-muted'}`}>
            {index < reached && <CheckIcon className="size-3.5" />}
            {STATUS_LABEL[step]}
          </span>
        </li>
      ))}
    </ol>
  )
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="border-line flex justify-between gap-4 border-b py-2.5 last:border-0">
      <dt className="text-muted">{label}</dt>
      <dd className="text-right font-semibold break-words" dir="auto">
        {value}
      </dd>
    </div>
  )
}

export function TicketPage({ user, id }: { user: SessionUser; id: number }) {
  const resource = useResource<Data>(`ticket:${id}`, async (get: Get) => {
    const [ticket, support] = await Promise.all([
      get(api.getTicket(id)),
      user.role === 'admin'
        ? get(api.listAccounts({ role: 'it_support', is_active: true, page_size: 100 })).then((p) => p.items)
        : Promise.resolve<Account[]>([]),
    ])
    return { ticket, support }
  })
  const action = useAction()
  // Kept above what is read: a note being written survives the data being cleared.
  const [step, setStep] = useState<Step | null>(null)
  const [note, setNote] = useState('')
  const [noteError, setNoteError] = useState('')
  // Null until the user picks something: '' is the pick "Unassigned".
  const [assignee, setAssignee] = useState<string | null>(null)
  const [saved, setSaved] = useState('')

  function close() {
    setStep(null)
    setNoteError('')
  }

  async function change(data: Data, operation: Parameters<typeof action.run<Ticket>>[0], said: string) {
    setSaved('')
    const done = await action.run(operation)
    if (!done) return false
    resource.replace({ ...data, ticket: done.value })
    setSaved(said)
    return true
  }

  async function submitStep(event: FormEvent, data: Data, chosen: Step) {
    event.preventDefault()
    const length = characterCount(note)
    if ((chosen.noteRequired && length === 0) || length > 500) {
      setNoteError(length > 500 ? 'Use at most 500 characters' : 'Give a reason or resolution note')
      return
    }
    const ok = await change(
      data,
      api.changeStatus(id, { status: chosen.to, version: data.ticket.version, note: length ? note : null }),
      `Status is now ${STATUS_LABEL[chosen.to].toLowerCase()}.`,
    )
    close()
    if (ok) setNote('')
  }

  return (
    <>
      <Link to="/tickets" className="text-primary inline-flex items-center gap-1 text-sm font-semibold">
        <ArrowLeftIcon className="size-4" />
        Back to list
      </Link>
      <PageHeader title={`Ticket #${id}`} />
      {saved && <Alert tone="success">{saved}</Alert>}
      {action.problem && (
        <div className="space-y-2">
          <Alert>{action.problem.fields[0]?.message ?? action.problem.message}</Alert>
          <Button
            variant="secondary"
            onClick={() => {
              action.clear()
              resource.reload()
            }}
          >
            <RefreshIcon className="size-4" />
            Reload ticket
          </Button>
        </div>
      )}
      <ResourceView resource={resource}>
        {(data) => {
          const { ticket, support } = data
          const steps = stepsFor(user.role, ticket)
          const candidates = support.filter((account) => account.id !== ticket.requester.id)
          const selected = assignee ?? String(ticket.assignee?.id ?? '')
          return (
            <div className="grid gap-6 xl:grid-cols-[2fr_1fr]">
              <div className="stagger space-y-6">
                <article className="card space-y-5 p-6">
                  <div className="flex flex-wrap gap-2">
                    <StatusBadge status={ticket.status} />
                    <PriorityBadge priority={ticket.priority} />
                  </div>
                  <h2 className="text-xl font-semibold break-words" dir="auto">
                    {ticket.title}
                  </h2>
                  <p className="leading-relaxed break-words whitespace-pre-wrap" dir="auto">
                    {ticket.description}
                  </p>
                </article>
                <section className="card space-y-4 p-6" aria-label="Progress">
                  <Progress status={ticket.status} />
                </section>
              </div>

              <div className="stagger space-y-6">
                {(steps.length > 0 || user.role === 'admin') && (
                  <section className="card space-y-4 p-6">
                    <h2 className="text-lg font-semibold">Actions</h2>
                    {steps.length > 0 && (
                      <div className="flex flex-wrap gap-2">
                        {steps.map((option) => (
                          <Button
                            key={option.label + option.to}
                            variant={option.danger ? 'secondary' : 'primary'}
                            disabled={needsAssignee(option, ticket)}
                            onClick={() => {
                              action.clear()
                              setSaved('')
                              setStep(option)
                            }}
                          >
                            {option.label}
                          </Button>
                        ))}
                      </div>
                    )}
                    {steps.some((option) => needsAssignee(option, ticket)) && (
                      <p className="text-muted text-sm">An assignee is needed before work can start.</p>
                    )}
                    {user.role === 'admin' && ticket.status !== 'closed' && (
                      <form
                        className="border-line space-y-3 border-t pt-4"
                        onSubmit={(event) => {
                          event.preventDefault()
                          const next = selected ? Number(selected) : null
                          if (next === (ticket.assignee?.id ?? null)) return
                          void change(
                            data,
                            api.assignTicket(id, { assignee_id: next, version: ticket.version }),
                            next === null ? 'Ticket unassigned.' : 'Assignee updated.',
                          ).then(() => setAssignee(null))
                        }}
                      >
                        <SelectField
                          label="Assignee"
                          value={selected}
                          onChange={(event) => setAssignee(event.target.value)}
                          options={[
                            { value: '', label: 'Unassigned' },
                            ...candidates.map((a) => ({ value: String(a.id), label: a.full_name })),
                            // A former support account may still hold a finished ticket.
                            ...(ticket.assignee && !candidates.some((a) => a.id === ticket.assignee!.id)
                              ? [{ value: String(ticket.assignee.id), label: `${ticket.assignee.full_name} (not active)` }]
                              : []),
                          ]}
                        />
                        <Button type="submit" variant="secondary" busy={action.busy}>
                          Save assignee
                        </Button>
                      </form>
                    )}
                  </section>
                )}
                <section className="card p-6">
                  <h2 className="mb-2 text-lg font-semibold">Details</h2>
                  <dl className="text-sm">
                    <Fact label="Requester" value={ticket.requester.full_name} />
                    <Fact label="Assignee" value={ticket.assignee?.full_name ?? 'Unassigned'} />
                    <Fact label="Raised" value={dateTime(ticket.created_at)} />
                    <Fact label="Updated" value={dateTime(ticket.updated_at)} />
                    {ticket.resolved_at && <Fact label="Resolved on" value={dateTime(ticket.resolved_at)} />}
                    {ticket.closed_at && <Fact label="Closed on" value={dateTime(ticket.closed_at)} />}
                  </dl>
                </section>
              </div>

              <Dialog title={step?.label ?? ''} open={step !== null} onClose={close}>
                {step && (
                  <form
                    noValidate
                    className="space-y-4"
                    onSubmit={(event) => void submitStep(event, data, step)}
                  >
                    <p className="text-muted text-sm">
                      The status changes to <strong>{STATUS_LABEL[step.to]}</strong>.
                    </p>
                    <TextArea
                      label={step.noteRequired ? 'Note' : 'Note (optional)'}
                      maximum={500}
                      value={note}
                      onChange={setNote}
                      error={noteError || undefined}
                    />
                    <div className="flex flex-wrap justify-end gap-2">
                      <DialogDismiss>Keep as it is</DialogDismiss>
                      <Button type="submit" variant={step.danger ? 'danger' : 'primary'} busy={action.busy}>
                        Confirm
                      </Button>
                    </div>
                  </form>
                )}
              </Dialog>
            </div>
          )
        }}
      </ResourceView>
    </>
  )
}
