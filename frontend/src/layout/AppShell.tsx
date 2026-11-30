// The frame of every page: skip link, navigation (a sidebar on wide screens, a top bar on
// narrow ones) and one main landmark.
//
// While who is signed in, or whether anyone is, is in doubt, the page is hidden and cannot be
// used. It stays mounted, so the same account or visitor finds it as it was.

import { use, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { NavLink } from 'react-router'
import { ApiError, describeError } from '../api/errors.ts'
import type { SessionUser } from '../api/types.ts'
import { Button } from '../components/Button.tsx'
import { DemoNotice } from '../components/DemoNotice.tsx'
import { Alert, ErrorState } from '../components/feedback.tsx'
import { FenceContext } from '../components/fence.ts'
import { DashboardIcon, KeyIcon, Logo, SignOutIcon, TicketIcon, UsersIcon } from '../components/icons.tsx'
import { PUBLIC_DEMO } from '../lib/demo.ts'
import { initials, ROLE_LABEL } from '../lib/format.ts'
import { SignOutProblemContext, useSessionStore, type SignOutProblem } from '../session/context.ts'
import { StaleError } from '../session/stale.ts'
import { BusyError, ownerOf, type Check } from '../session/store.ts'

const LINK =
  'rounded-control flex items-center gap-3 px-3 py-2 text-sm font-semibold text-bar-muted transition-[color,background-color,translate] duration-200 hover:bg-white/10 hover:text-white lg:hover:translate-x-1 aria-[current=page]:bg-white aria-[current=page]:text-ink aria-[current=page]:shadow-lg'

/**
 * A check shows who is signed in when it is answered, not what became of a request without an
 * answer, so neither is worded as the other.
 */
function signOutText({ error }: SignOutProblem, check: Check): string {
  if (error instanceof ApiError && error.uncertain) {
    return check === 'confirmed'
      ? 'Sign-out was not confirmed. At the last check you were still signed in, which does not show what became of the request. You can try again.'
      : 'Sign-out was not confirmed. Who is signed in must be checked before trying again.'
  }
  const refused = check === 'confirmed' ? 'You are still signed in.' : 'Sign-out did not happen.'
  return `${refused} ${describeError(error)}`
}

function Navigation({
  user,
  hidden,
  onProblem,
}: {
  user: SessionUser
  hidden: boolean
  onProblem: (problem: SignOutProblem | null) => void
}) {
  const store = useSessionStore()
  const [busy, setBusy] = useState(false)
  const concealed = hidden ? 'invisible' : ''

  async function signOut() {
    const askedBy = ownerOf(store.getState())
    setBusy(true)
    onProblem(null)
    try {
      await store.signOut()
    } catch (error) {
      // Neither of these leaves anything to tell: the page already shows what happened.
      // Nor does a failure once another account or role is shown.
      const dropped = error instanceof StaleError || error instanceof BusyError
      if (!dropped && ownerOf(store.getState()) === askedBy) onProblem({ error })
    } finally {
      setBusy(false)
    }
  }

  return (
    <header className="on-dark aurora text-white lg:fixed lg:inset-y-0 lg:left-0 lg:w-64">
      <div className="grid-lines flex h-full flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 lg:flex-col lg:flex-nowrap lg:items-stretch lg:gap-6 lg:overflow-y-auto lg:py-6">
        <div className="flex items-center gap-3">
          <Logo />
          <div className="leading-tight">
            <p className="font-display font-bold tracking-wide">NEXORA IT</p>
            <p className="text-bar-muted hidden text-xs lg:block">Service management</p>
          </div>
        </div>

        {!user.must_change_password && (
          <nav aria-label="Main" inert={hidden} className={`order-last flex w-full flex-wrap gap-1 sm:order-none sm:w-auto lg:flex-col ${concealed}`}>
            <NavLink to="/" end className={LINK}>
              <DashboardIcon />
              Dashboard
            </NavLink>
            <NavLink to="/tickets" className={LINK}>
              <TicketIcon />
              Tickets
            </NavLink>
            {user.role === 'admin' && (
              <NavLink to="/admin/users" className={LINK}>
                <UsersIcon />
                Users
              </NavLink>
            )}
          </nav>
        )}

        <div
          inert={hidden}
          className={`ml-auto flex flex-wrap items-center gap-3 lg:mt-auto lg:ml-0 lg:flex-col lg:items-stretch lg:rounded-2xl lg:border lg:border-white/10 lg:bg-white/5 lg:p-3 ${concealed}`}
        >
          <div className="flex min-w-0 items-center gap-3">
            <span
              aria-hidden="true"
              className="from-primary grid size-9 shrink-0 place-items-center rounded-full bg-linear-to-br to-sky-700 text-xs font-bold"
            >
              {initials(user.full_name)}
            </span>
            <div className="min-w-0 leading-tight max-sm:sr-only">
              <p className="text-sm font-semibold break-all" dir="auto">
                {user.full_name}
              </p>
              <p className="text-bar-muted text-xs">{ROLE_LABEL[user.role]}</p>
            </div>
          </div>
          <div className="flex flex-wrap gap-2 lg:flex-col">
            {!user.must_change_password && !PUBLIC_DEMO && (
              <NavLink to="/change-password" className={LINK}>
                <KeyIcon className="size-4" />
                <span className="max-sm:sr-only">Change password</span>
              </NavLink>
            )}
            <Button
              variant="secondary"
              busy={busy}
              onClick={() => void signOut()}
              className="border-white/20! bg-white/10! text-white! hover:bg-white/20!"
            >
              <SignOutIcon className="size-4" />
              Sign out
            </Button>
          </div>
        </div>
      </div>
    </header>
  )
}

/** Hiding takes the focus away; it is given back when the same page is shown again. */
function useFocusKept(fenced: boolean) {
  const lastFocused = useRef<Element | null>(null)

  useLayoutEffect(() => {
    if (fenced) return
    const element = lastFocused.current
    if (element instanceof HTMLElement && element.isConnected && document.activeElement === document.body) {
      element.focus()
    }
  }, [fenced])

  return (event: { target: Element }) => {
    lastFocused.current = event.target
  }
}

export function AppShell({
  user,
  check = 'confirmed',
  children,
}: {
  user: SessionUser | null
  check?: Check
  children: ReactNode
}) {
  const store = useSessionStore()
  const [problem, setProblem] = use(SignOutProblemContext)
  const fenced = check !== 'confirmed'
  const rememberFocus = useFocusKept(fenced)
  const problemText = problem && user ? signOutText(problem, check) : null
  return (
    <div className="min-h-screen" onFocus={rememberFocus}>
      <a
        href="#main"
        className="bg-surface text-primary rounded-control sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-20 focus:px-3 focus:py-2"
      >
        Skip to content
      </a>
      {/* This tab's own sign-out keeps the bar: who is asking is not in doubt. */}
      {user && (
        <Navigation user={user} hidden={check === 'checking' || check === 'failed'} onProblem={setProblem} />
      )}
      <main id="main" tabIndex={-1} className={user ? 'px-4 py-6 sm:px-6 lg:ml-64 lg:px-10 lg:py-8' : ''}>
        <div className={user ? 'mx-auto max-w-6xl space-y-4' : ''}>
          {PUBLIC_DEMO && user && <DemoNotice />}
          {problemText && <Alert>{problemText}</Alert>}
          {(check === 'checking' || check === 'changing') && (
            <>
              {/* The page's own heading is hidden meanwhile. */}
              <h1 className="sr-only">Please wait</h1>
              <p role="status" className="card sticky top-2 z-10 m-2 px-4 py-3 text-sm font-semibold">
                {check === 'checking' ? 'Checking who is signed in…' : 'Please wait…'}
              </p>
            </>
          )}
          {check === 'failed' && (
            <div className="space-y-4 p-4">
              <h1 className="text-2xl font-bold">Cannot confirm who is signed in</h1>
              <ErrorState message="Nothing is shown until this has been checked." onRetry={() => void store.retry()} />
            </div>
          )}
          <FenceContext value={fenced}>
            {/* Enters on every navigation: the shell is mounted afresh for each route. */}
            <div inert={fenced} className={`rise space-y-6 ${fenced ? 'invisible' : ''}`}>
              {children}
            </div>
          </FenceContext>
        </div>
      </main>
    </div>
  )
}
