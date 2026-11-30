import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import { Button } from '../components/Button.tsx'
import { DemoRestriction } from '../components/DemoNotice.tsx'
import { Alert, ErrorSummary, type Problem } from '../components/feedback.tsx'
import { PasswordField } from '../components/fields.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { problemOf } from '../data/problem.ts'
import { PUBLIC_DEMO } from '../lib/demo.ts'
import { passwordProblem } from '../lib/format.ts'
import { useSession, useSessionStore } from '../session/context.ts'

const EMPTY = { current: '', next: '', again: '' }

export function ChangePasswordPage() {
  const store = useSessionStore()
  const session = useSession()
  const [values, setValues] = useState(EMPTY)
  const [problems, setProblems] = useState<Problem[]>([])
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const forced = session.status === 'must-change-password'

  const set = (name: keyof typeof EMPTY) => (event: { target: { value: string } }) =>
    setValues((before) => ({ ...before, [name]: event.target.value }))
  const problem = (control: string) => problems.find((p) => p.control === control)?.message

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy) return
    setDone(false)
    const found: Problem[] = []
    if (!values.current) found.push({ control: 'current-password', message: 'Enter your current password' })
    const weak = passwordProblem(values.next)
    if (weak) found.push({ control: 'new-password', message: `New password: ${weak}` })
    else if (values.next === values.current) {
      found.push({ control: 'new-password', message: 'New password must differ from the current one' })
    }
    if (values.next !== values.again) {
      found.push({ control: 'repeat-password', message: 'The new passwords do not match' })
    }
    setProblems(found)
    if (found.length) return

    setBusy(true)
    try {
      await store.changePassword({ current_password: values.current, new_password: values.next })
      setValues(EMPTY)
      setDone(true)
    } catch (error) {
      const failed = problemOf(error)
      if (failed) {
        setProblems(
          failed.fields.length
            ? failed.fields.map((field) => ({
                control: field.field === 'new_password' ? 'new-password' : 'current-password',
                message: field.message,
              }))
            : [{ message: failed.message }],
        )
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="mx-auto max-w-lg space-y-6">
      <PageHeader
        title="Change password"
        description={
          forced
            ? 'You are using a temporary password. Choose your own to continue.'
            : 'Changing it signs you out everywhere else.'
        }
      />
      {done && (
        <Alert tone="success">
          Your password was changed.{' '}
          <Link to="/" className="underline">
            Continue
          </Link>
        </Alert>
      )}
      {PUBLIC_DEMO && (
        <DemoRestriction>Demo passwords are shared, so they cannot be changed here.</DemoRestriction>
      )}
      <ErrorSummary problems={problems} />
      <form noValidate className="card space-y-5 p-6" onSubmit={(event) => void submit(event)}>
        <PasswordField
          id="current-password"
          label="Current password"
          autoComplete="current-password"
          value={values.current}
          onChange={set('current')}
          error={problem('current-password')}
        />
        <PasswordField
          id="new-password"
          label="New password"
          autoComplete="new-password"
          hint="12 to 128 characters. A long phrase is a good choice."
          value={values.next}
          onChange={set('next')}
          error={problem('new-password')}
        />
        <PasswordField
          id="repeat-password"
          label="Repeat new password"
          autoComplete="new-password"
          value={values.again}
          onChange={set('again')}
          error={problem('repeat-password')}
        />
        <Button type="submit" busy={busy} disabled={PUBLIC_DEMO}>
          Change password
        </Button>
      </form>
    </div>
  )
}
