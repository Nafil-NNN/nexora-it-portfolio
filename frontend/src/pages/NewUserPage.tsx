import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import * as api from '../api/operations.ts'
import type { Account, Role } from '../api/types.ts'
import { Button } from '../components/Button.tsx'
import { buttonClass } from '../components/buttonClass.ts'
import { DemoRestriction } from '../components/DemoNotice.tsx'
import { Alert, ErrorSummary, type Problem } from '../components/feedback.tsx'
import { SelectField, TextField } from '../components/fields.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { TemporaryPassword } from '../components/TemporaryPassword.tsx'
import { useAction } from '../data/useAction.ts'
import { PUBLIC_DEMO } from '../lib/demo.ts'
import { passwordProblem, ROLE_LABEL } from '../lib/format.ts'

const EMPTY = { email: '', full_name: '', role: 'employee' as Role, temporary_password: '' }

export function NewUserPage() {
  const action = useAction()
  const [values, setValues] = useState(EMPTY)
  const [problems, setProblems] = useState<Problem[]>([])
  const [created, setCreated] = useState<Account | null>(null)
  const error = (control: string) => problems.find((p) => p.control === control)?.message
  const serverFields: Problem[] = (action.problem?.fields ?? []).map((field) => ({
    control: `user-${field.field}`,
    message: field.message,
  }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    action.clear()
    setCreated(null)
    const found: Problem[] = []
    if (!values.email.trim()) found.push({ control: 'user-email', message: 'Enter an email address' })
    if (!values.full_name.trim()) found.push({ control: 'user-full_name', message: 'Enter a name' })
    const weak = passwordProblem(values.temporary_password)
    if (weak) found.push({ control: 'user-temporary_password', message: `Temporary password: ${weak}` })
    setProblems(found)
    if (found.length) return
    const done = await action.run(api.createAccount(values))
    if (done) {
      setCreated(done.value)
      setValues(EMPTY)
    }
  }

  return (
    <div className="mx-auto max-w-xl space-y-6">
      <PageHeader title="New user" description="The account starts with a temporary password." />
      {PUBLIC_DEMO && <DemoRestriction>Creating accounts is turned off in this demonstration.</DemoRestriction>}
      {created && (
        <Alert tone="success">
          Account created for {created.full_name}. Give them the temporary password privately.{' '}
          <Link to={`/admin/users/${created.id}`} className="underline">
            Open account
          </Link>
        </Alert>
      )}
      <ErrorSummary problems={problems.length ? problems : serverFields} />
      {action.problem && !serverFields.length && <Alert>{action.problem.message}</Alert>}
      <form noValidate className="card space-y-5 p-6" onSubmit={(event) => void submit(event)}>
        <TextField
          id="user-full_name"
          label="Full name"
          autoComplete="off"
          value={values.full_name}
          onChange={(event) => setValues({ ...values, full_name: event.target.value })}
          error={error('user-full_name')}
          dir="auto"
        />
        <TextField
          id="user-email"
          label="Email address"
          type="email"
          autoComplete="off"
          hint="Cannot be changed later."
          value={values.email}
          onChange={(event) => setValues({ ...values, email: event.target.value })}
          error={error('user-email')}
        />
        <SelectField
          label="Role"
          value={values.role}
          onChange={(event) => setValues({ ...values, role: event.target.value as Role })}
          options={(['employee', 'it_support', 'admin'] as const).map((v) => ({ value: v, label: ROLE_LABEL[v] }))}
        />
        <TemporaryPassword
          id="user-temporary_password"
          value={values.temporary_password}
          onChange={(temporary_password) => setValues((before) => ({ ...before, temporary_password }))}
          error={error('user-temporary_password')}
        />
        <div className="flex flex-wrap justify-end gap-2">
          <Link to="/admin/users" className={buttonClass('secondary')}>
            Cancel
          </Link>
          <Button type="submit" busy={action.busy} disabled={PUBLIC_DEMO}>
            Create account
          </Button>
        </div>
      </form>
    </div>
  )
}
