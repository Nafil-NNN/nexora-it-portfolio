import { useState, type FormEvent } from 'react'
import { Link, useNavigate } from 'react-router'
import * as api from '../api/operations.ts'
import type { Priority } from '../api/types.ts'
import { Button } from '../components/Button.tsx'
import { buttonClass } from '../components/buttonClass.ts'
import { Alert, ErrorSummary, type Problem } from '../components/feedback.tsx'
import { TextArea, TextField } from '../components/fields.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { useAction } from '../data/useAction.ts'
import { PRIORITIES, PRIORITY_LABEL } from '../lib/format.ts'
import { characterCount } from '../lib/text.ts'

const HELP: Record<Priority, string> = {
  low: 'Can wait',
  medium: 'Normal work',
  high: 'Blocking me',
  urgent: 'Many affected',
}

export function NewTicketPage() {
  const navigate = useNavigate()
  const action = useAction()
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [priority, setPriority] = useState<Priority>('medium')
  const [problems, setProblems] = useState<Problem[]>([])
  const error = (control: string) => problems.find((p) => p.control === control)?.message
  const server = action.problem
  const serverFields: Problem[] = (server?.fields ?? []).map((field) => ({
    control: `ticket-${field.field}`,
    message: field.message,
  }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    action.clear()
    const found: Problem[] = []
    const titleLength = characterCount(title)
    const length = characterCount(description)
    if (titleLength < 5 || titleLength > 150) {
      found.push({ control: 'ticket-title', message: 'Title: use 5 to 150 characters' })
    }
    if (length < 10 || length > 5000) {
      found.push({ control: 'ticket-description', message: 'Description: use 10 to 5000 characters' })
    }
    setProblems(found)
    if (found.length) return
    const created = await action.run(api.createTicket({ title, description, priority }))
    if (created) void navigate(`/tickets/${created.value.id}`)
  }

  return (
    <div className="mx-auto max-w-2xl space-y-6">
      <PageHeader title="New ticket" description="Describe the problem once; the service desk takes it from there." />
      <ErrorSummary problems={problems.length ? problems : serverFields} />
      {server && !serverFields.length && (
        <Alert>
          {server.message}{' '}
          <Link to="/tickets" className="underline">
            Check the list
          </Link>
        </Alert>
      )}
      <form noValidate className="card space-y-5 p-6" onSubmit={(event) => void submit(event)}>
        <TextField
          id="ticket-title"
          label="Title"
          hint="A short summary, 5 to 150 characters."
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          error={error('ticket-title')}
          dir="auto"
        />
        <TextArea
          id="ticket-description"
          label="Description"
          maximum={5000}
          value={description}
          onChange={setDescription}
          error={error('ticket-description')}
        />
        <fieldset className="space-y-2">
          <legend className="text-sm font-semibold">Priority</legend>
          <div className="grid gap-2 sm:grid-cols-4">
            {PRIORITIES.map((value) => (
              <label
                key={value}
                className="rounded-control border-line has-checked:border-primary has-checked:bg-primary-tint lift flex cursor-pointer gap-2 border p-3 has-checked:shadow-lift"
              >
                <input
                  type="radio"
                  name="priority"
                  value={value}
                  checked={priority === value}
                  onChange={() => setPriority(value)}
                  className="accent-primary mt-1"
                />
                <span>
                  <span className="block text-sm font-semibold">{PRIORITY_LABEL[value]}</span>
                  <span className="text-muted block text-xs">{HELP[value]}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="flex flex-wrap justify-end gap-2">
          <Link to="/tickets" className={buttonClass('secondary')}>
            Cancel
          </Link>
          <Button type="submit" busy={action.busy}>
            Submit ticket
          </Button>
        </div>
      </form>
    </div>
  )
}
