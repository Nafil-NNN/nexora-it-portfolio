import { useState, type FormEvent } from 'react'
import { Link } from 'react-router'
import * as api from '../api/operations.ts'
import type { Account, Role, SessionUser, UpdateAccountRequest } from '../api/types.ts'
import { AccountState } from '../components/AccountState.tsx'
import { Button } from '../components/Button.tsx'
import { Dialog } from '../components/Dialog.tsx'
import { DemoRestriction } from '../components/DemoNotice.tsx'
import { DialogDismiss } from '../components/DialogDismiss.tsx'
import { Alert } from '../components/feedback.tsx'
import { SelectField, TextField } from '../components/fields.tsx'
import { ArrowLeftIcon, RefreshIcon } from '../components/icons.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { ResourceView } from '../components/ResourceView.tsx'
import { TemporaryPassword } from '../components/TemporaryPassword.tsx'
import { useAction } from '../data/useAction.ts'
import { useResource } from '../data/useResource.ts'
import { PUBLIC_DEMO } from '../lib/demo.ts'
import { initials, passwordProblem, ROLE_LABEL } from '../lib/format.ts'

type Asking = 'deactivate' | 'reactivate' | 'reset' | null

export function UserPage({ user, id }: { user: SessionUser; id: number }) {
  const resource = useResource(`account:${id}`, (get) => get(api.getAccount(id)))
  const action = useAction()
  const [draft, setDraft] = useState<{ full_name?: string; role?: Role }>({})
  const [asking, setAsking] = useState<Asking>(null)
  const [password, setPassword] = useState('')
  const [passwordError, setPasswordError] = useState('')
  const [saved, setSaved] = useState('')
  const self = user.id === id

  function close() {
    setAsking(null)
    setPassword('')
    setPasswordError('')
  }

  async function update(change: UpdateAccountRequest, said: string) {
    setSaved('')
    const done = await action.run(api.updateAccount(id, change))
    if (!done) return
    resource.replace(done.value)
    setDraft({})
    setSaved(said)
  }

  async function confirm(event: FormEvent) {
    event.preventDefault()
    if (asking === 'deactivate') {
      await update({ is_active: false }, 'Account deactivated and signed out.')
      close()
      return
    }
    const weak = passwordProblem(password)
    if (weak) {
      setPasswordError(weak)
      return
    }
    if (asking === 'reactivate') {
      await update({ is_active: true, temporary_password: password }, 'Account reactivated.')
    } else {
      setSaved('')
      const done = await action.run(api.resetAccountPassword(id, { temporary_password: password }))
      if (done) {
        setSaved('Password reset. The account is signed out and must choose a new one.')
        resource.reload()
      }
    }
    close()
  }

  const titles = { deactivate: 'Deactivate account', reactivate: 'Reactivate account', reset: 'Reset password' }

  return (
    <>
      <Link to="/admin/users" className="text-primary inline-flex items-center gap-1 text-sm font-semibold">
        <ArrowLeftIcon className="size-4" />
        Back to list
      </Link>
      <PageHeader title={`User #${id}`} />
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
            Reload account
          </Button>
        </div>
      )}
      <ResourceView resource={resource}>
        {(account: Account) => {
          const name = draft.full_name ?? account.full_name
          const role = draft.role ?? account.role
          const changed: UpdateAccountRequest = {
            ...(name.trim() !== account.full_name ? { full_name: name } : {}),
            ...(role !== account.role ? { role } : {}),
          }
          return (
            <div className="space-y-6">
              <section className="card flex flex-wrap items-center gap-4 p-6">
                <span
                  aria-hidden="true"
                  className="bg-primary grid size-14 place-items-center rounded-2xl text-lg font-bold text-white"
                >
                  {initials(account.full_name)}
                </span>
                <div className="min-w-0 flex-1">
                  <h2 className="text-xl font-semibold break-words" dir="auto">
                    {account.full_name}
                  </h2>
                  <p className="text-muted break-all">{account.email}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-semibold">{ROLE_LABEL[account.role]}</span>
                  <AccountState account={account} />
                </div>
              </section>

              {PUBLIC_DEMO && (
                <DemoRestriction>This account cannot be changed in the demonstration.</DemoRestriction>
              )}

              <fieldset disabled={PUBLIC_DEMO} className="stagger grid min-w-0 gap-6 lg:grid-cols-2">
                <form
                  className="card space-y-4 p-6"
                  onSubmit={(event) => {
                    event.preventDefault()
                    if (Object.keys(changed).length) void update(changed, 'Changes saved.')
                  }}
                >
                  <h2 className="text-lg font-semibold">Profile</h2>
                  <TextField
                    label="Full name"
                    autoComplete="off"
                    value={name}
                    onChange={(event) => setDraft({ ...draft, full_name: event.target.value })}
                    dir="auto"
                  />
                  <SelectField
                    label="Role"
                    value={role}
                    disabled={self}
                    hint={self ? 'You cannot change your own role.' : 'Changing the role signs the account out.'}
                    onChange={(event) => setDraft({ ...draft, role: event.target.value as Role })}
                    options={(['employee', 'it_support', 'admin'] as const).map((v) => ({
                      value: v,
                      label: ROLE_LABEL[v],
                    }))}
                  />
                  <Button type="submit" busy={action.busy} disabled={!Object.keys(changed).length}>
                    Save changes
                  </Button>
                </form>

                <section className="card space-y-4 p-6">
                  <h2 className="text-lg font-semibold">Access</h2>
                  {self ? (
                    <p className="text-muted">
                      This is your own account. Use{' '}
                      <Link to="/change-password" className="text-primary underline">
                        change password
                      </Link>
                      ; another administrator handles the rest.
                    </p>
                  ) : (
                    <>
                      <p className="text-muted text-sm">
                        {account.is_active
                          ? 'Deactivating signs the account out. Open work assigned to IT support returns to the queue.'
                          : 'Reactivating needs a new temporary password.'}
                      </p>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          variant={account.is_active ? 'danger' : 'primary'}
                          onClick={() => setAsking(account.is_active ? 'deactivate' : 'reactivate')}
                        >
                          {account.is_active ? 'Deactivate' : 'Reactivate'}
                        </Button>
                        <Button variant="secondary" onClick={() => setAsking('reset')}>
                          Reset password
                        </Button>
                      </div>
                    </>
                  )}
                </section>
              </fieldset>
            </div>
          )
        }}
      </ResourceView>

      <Dialog title={asking ? titles[asking] : ''} open={asking !== null && resource.status === 'ready'} onClose={close}>
        <form noValidate className="space-y-4" onSubmit={(event) => void confirm(event)}>
          {asking === 'deactivate' ? (
            <p>This account will no longer be able to sign in.</p>
          ) : (
            <TemporaryPassword value={password} onChange={setPassword} error={passwordError || undefined} />
          )}
          <div className="flex flex-wrap justify-end gap-2">
            <DialogDismiss>Cancel</DialogDismiss>
            <Button type="submit" variant={asking === 'deactivate' ? 'danger' : 'primary'} busy={action.busy}>
              Confirm
            </Button>
          </div>
        </form>
      </Dialog>
    </>
  )
}
