import { Link, useSearchParams } from 'react-router'
import * as api from '../api/operations.ts'
import type { Role } from '../api/types.ts'
import { AccountState } from '../components/AccountState.tsx'
import { buttonClass } from '../components/buttonClass.ts'
import { Pagination, ResponsiveTable } from '../components/data.tsx'
import { EmptyState } from '../components/feedback.tsx'
import { SelectField } from '../components/fields.tsx'
import { PlusIcon } from '../components/icons.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { ResourceView } from '../components/ResourceView.tsx'
import { DemoRestriction } from '../components/DemoNotice.tsx'
import { useResource } from '../data/useResource.ts'
import { PUBLIC_DEMO } from '../lib/demo.ts'
import { initials, ROLE_LABEL } from '../lib/format.ts'

const PAGE_SIZE = 10
const ROLES: readonly Role[] = ['employee', 'it_support', 'admin']

export function UsersPage() {
  const [params, setParams] = useSearchParams()
  const role = ROLES.find((value) => value === params.get('role'))
  const state = params.get('state')
  const active = state === 'active' ? true : state === 'inactive' ? false : undefined
  const wanted = Number(params.get('page'))
  const page = Number.isSafeInteger(wanted) && wanted > 0 && wanted <= 1_000_000 ? wanted : 1
  const resource = useResource(`users:${role}:${active}:${page}`, (get) =>
    get(api.listAccounts({ role, is_active: active, page, page_size: PAGE_SIZE })),
  )

  function show(name: 'role' | 'state' | 'page', value: string) {
    const search = new URLSearchParams(params)
    if (value && !(name === 'page' && value === '1')) search.set(name, value)
    else search.delete(name)
    if (name !== 'page') search.delete('page')
    setParams(search)
  }

  return (
    <>
      <PageHeader
        title="Users"
        description="Accounts, roles and access."
        actions={
          PUBLIC_DEMO ? undefined : (
            <Link to="/admin/users/new" className={buttonClass()}>
              <PlusIcon className="size-4" />
              New user
            </Link>
          )
        }
      />
      {PUBLIC_DEMO && <DemoRestriction>Creating and changing accounts is turned off in this demonstration.</DemoRestriction>}
      <div className="card grid gap-4 p-4 sm:grid-cols-[14rem_14rem]">
        <SelectField
          label="Role"
          value={role ?? ''}
          onChange={(event) => show('role', event.target.value)}
          options={[{ value: '', label: 'Any role' }, ...ROLES.map((v) => ({ value: v, label: ROLE_LABEL[v] }))]}
        />
        <SelectField
          label="State"
          value={active === undefined ? '' : state!}
          onChange={(event) => show('state', event.target.value)}
          options={[
            { value: '', label: 'Active and inactive' },
            { value: 'active', label: 'Active' },
            { value: 'inactive', label: 'Inactive' },
          ]}
        />
      </div>
      <ResourceView resource={resource}>
        {(list) =>
          list.items.length === 0 ? (
            <EmptyState title="No account matches these filters" />
          ) : (
            <div className="space-y-4">
              <p className="text-muted text-sm" aria-live="polite">
                {list.total} {list.total === 1 ? 'account' : 'accounts'}
              </p>
              <ResponsiveTable
                caption="Account list"
                rows={list.items}
                rowKey={(account) => account.id}
                columns={[
                  {
                    heading: 'Name',
                    cell: (account) => (
                      <span className="flex items-center gap-3">
                        <span
                          aria-hidden="true"
                          className="bg-primary-tint text-primary grid size-9 shrink-0 place-items-center rounded-full text-xs font-bold"
                        >
                          {initials(account.full_name)}
                        </span>
                        <Link to={`/admin/users/${account.id}`} className="text-primary font-semibold hover:underline" dir="auto">
                          {account.full_name}
                        </Link>
                      </span>
                    ),
                  },
                  { heading: 'Email', cell: (account) => <span className="break-all">{account.email}</span> },
                  { heading: 'Role', cell: (account) => ROLE_LABEL[account.role] },
                  { heading: 'State', cell: (account) => <AccountState account={account} /> },
                ]}
              />
              <Pagination
                page={list.page}
                pageSize={list.page_size}
                total={list.total}
                onPage={(next) => show('page', String(next))}
              />
            </div>
          )
        }
      </ResourceView>
    </>
  )
}
