// Which screen a route shows. Guarded has already decided that it may be shown.

import { Link, useParams } from 'react-router'
import { buttonClass } from '../components/buttonClass.ts'
import { PageHeader } from '../components/PageHeader.tsx'
import type { RouteInfo } from '../routing/access.ts'
import { useSession } from '../session/context.ts'
import { ChangePasswordPage } from './ChangePasswordPage.tsx'
import { DashboardPage } from './DashboardPage.tsx'
import { LoginPage } from './LoginPage.tsx'
import { NewTicketPage } from './NewTicketPage.tsx'
import { NewUserPage } from './NewUserPage.tsx'
import { TicketPage } from './TicketPage.tsx'
import { TicketsPage } from './TicketsPage.tsx'
import { UserPage } from './UserPage.tsx'
import { UsersPage } from './UsersPage.tsx'

function NotFound() {
  return (
    <>
      <PageHeader title="Not found" description="There is no such page." />
      <Link to="/" className={buttonClass()}>
        Go to the start
      </Link>
    </>
  )
}

export function Page({ route }: { route: RouteInfo }) {
  const session = useSession()
  const { id: raw } = useParams()
  if (route.path === '/login') return <LoginPage />
  if (!('user' in session)) return null
  const { user } = session

  const id = raw !== undefined && /^[1-9]\d{0,14}$/.test(raw) ? Number(raw) : null
  if (route.path === '*' || (raw !== undefined && id === null)) return <NotFound />

  // Keyed by what is shown, so that nothing typed for one record appears on another.
  switch (route.path) {
    case '/':
      return <DashboardPage user={user} />
    case '/change-password':
      return <ChangePasswordPage />
    case '/tickets':
      return <TicketsPage user={user} />
    case '/tickets/new':
      return <NewTicketPage />
    case '/tickets/:id':
      return <TicketPage key={id} user={user} id={id!} />
    case '/admin/users':
      return <UsersPage />
    case '/admin/users/new':
      return <NewUserPage />
    case '/admin/users/:id':
      return <UserPage key={id} user={user} id={id!} />
    default:
      return <NotFound />
  }
}
