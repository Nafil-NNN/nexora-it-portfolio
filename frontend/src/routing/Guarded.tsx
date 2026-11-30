import { Navigate, useLocation } from 'react-router'
import { PageHeader } from '../components/PageHeader.tsx'
import { ErrorState, Skeleton } from '../components/feedback.tsx'
import { AppShell } from '../layout/AppShell.tsx'
import { Page } from '../pages/Page.tsx'
import { useSession, useSessionStore } from '../session/context.ts'
import { ownerOf } from '../session/store.ts'
import { decide, type RouteInfo } from './access.ts'

/** Shows a route only to those who may see it. A refused route calls nothing. */
export function Guarded({ route }: { route: RouteInfo }) {
  const session = useSession()
  const store = useSessionStore()
  const location = useLocation()
  const decision = decide(session, route.access, location, location.state?.returnTo)
  const user = 'user' in session ? session.user : null
  const check = 'check' in session ? session.check : undefined
  // A different account or role starts with a fresh page, with nothing kept from before.
  const owner = ownerOf(session) ?? 'visitor'

  switch (decision.show) {
    case 'redirect':
      return <Navigate to={decision.to} replace state={{ returnTo: decision.returnTo }} />
    case 'loading':
      return (
        <AppShell user={null}>
          <Skeleton />
        </AppShell>
      )
    case 'unreachable':
      return (
        <AppShell user={null}>
          <PageHeader title="Cannot reach the server" />
          <ErrorState
            message="Whether you are signed in could not be checked."
            onRetry={() => void store.retry()}
          />
        </AppShell>
      )
    case 'forbidden':
      return (
        <AppShell key={owner} user={user} check={check}>
          <PageHeader title="You do not have access" />
          <p>This page is not available for your role.</p>
        </AppShell>
      )
    case 'page':
      return (
        <AppShell key={owner} user={user} check={check}>
          <Page route={route} />
        </AppShell>
      )
  }
}
