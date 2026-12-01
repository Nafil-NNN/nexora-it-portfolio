import { useEffect, useState, type FormEvent } from 'react'
import type { DemoAccount, Role } from '../api/types.ts'
import { Button } from '../components/Button.tsx'
import { Alert } from '../components/feedback.tsx'
import { PasswordField, TextField } from '../components/fields.tsx'
import { BoltIcon, ChartIcon, Logo, ShieldIcon } from '../components/icons.tsx'
import { DemoNotice } from '../components/DemoNotice.tsx'
import { PageHeader } from '../components/PageHeader.tsx'
import { QuickAccess } from '../components/QuickAccess.tsx'
import { problemOf } from '../data/problem.ts'
import { PUBLIC_DEMO } from '../lib/demo.ts'
import { useSession, useSessionStore } from '../session/context.ts'

const HIGHLIGHTS = [
  [BoltIcon, 'From request to resolution', 'Raise, assign and track every ticket with a clear owner.'],
  [ChartIcon, 'Live service overview', 'See what is open, moving and done, scoped to your role.'],
  [ShieldIcon, 'Built around access control', 'Role-based views and sessions that never mix accounts.'],
] as const

/** The moving backdrop and what it says. The movement can be paused. */
function Showcase() {
  const [paused, setPaused] = useState(false)
  return (
    <div className="on-dark bg-bar relative hidden overflow-hidden text-white lg:block" data-motion={paused ? 'paused' : 'running'}>
      <div aria-hidden="true">
        <div className="grid-lines grid-moving" />
        <div className="orb -top-24 -left-20 size-[30rem] bg-indigo-500/50" />
        <div className="orb top-1/3 -right-40 size-[24rem] bg-fuchsia-600/30" style={{ animationDelay: '-6s' }} />
        <div className="orb -bottom-32 left-1/4 size-[28rem] bg-sky-500/30" style={{ animationDelay: '-11s' }} />
      </div>
      <div className="relative flex h-full flex-col justify-between gap-10 p-12">
        <div className="slide-in flex items-center gap-3">
          <Logo className="size-11" />
          <p className="font-display text-lg font-bold tracking-wide">NEXORA IT</p>
        </div>
        <div className="max-w-xl space-y-10">
          <p className="font-display headline-shine rise text-4xl leading-tight font-bold xl:text-5xl">
            IT service, handled with clarity.
          </p>
          <ul className="space-y-5">
            {HIGHLIGHTS.map(([Icon, title, text], index) => (
              <li key={title} className="slide-in flex gap-4" style={{ animationDelay: `${180 + index * 120}ms` }}>
                <span className="rounded-control h-fit border border-white/15 bg-white/10 p-2.5 backdrop-blur-sm">
                  <Icon />
                </span>
                <span>
                  <span className="block font-semibold">{title}</span>
                  <span className="text-bar-muted block text-sm">{text}</span>
                </span>
              </li>
            ))}
          </ul>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-bar-muted flex items-center gap-3 text-sm">
            <span aria-hidden="true" className="pulse-dot size-2 rounded-full bg-emerald-400" />
            Portfolio demonstration with synthetic data only.
          </p>
          <button
            type="button"
            aria-pressed={paused}
            onClick={() => setPaused(!paused)}
            className="rounded-control text-bar-muted border border-white/20 px-3 py-1.5 text-xs font-semibold hover:bg-white/10 hover:text-white motion-reduce:hidden"
          >
            Pause motion
          </button>
        </div>
      </div>
    </div>
  )
}

export function LoginPage() {
  const store = useSessionStore()
  const session = useSession()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [accounts, setAccounts] = useState<DemoAccount[]>([])
  const [entering, setEntering] = useState<Role | null>(null)
  const ended = session.status === 'signed-out' && session.reason === 'ended'
  const quick = accounts.length > 0

  useEffect(() => {
    if (!PUBLIC_DEMO) return
    let live = true
    // Without an answer, the email form is all there is.
    store.demoAccounts().then(
      (offered) => live && setAccounts(offered),
      () => {},
    )
    return () => {
      live = false
    }
  }, [store])

  async function enter(role: Role) {
    if (busy || entering) return
    setEntering(role)
    setMessage('')
    try {
      await store.signInDemo(role)
    } catch (error) {
      const problem = problemOf(error)
      if (problem) setMessage(problem.message)
    } finally {
      setEntering(null)
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (busy || entering) return
    if (!email.trim() || !password) {
      setMessage('Enter your email address and password.')
      return
    }
    setBusy(true)
    setMessage('')
    try {
      await store.signIn({ email: email.trim(), password })
    } catch (error) {
      const problem = problemOf(error)
      if (problem) setMessage(problem.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="grid min-h-screen lg:grid-cols-[1.1fr_1fr]">
      <div className="flex items-center justify-center px-4 py-10 lg:order-last">
        <div className={`stagger w-full space-y-6 ${PUBLIC_DEMO ? 'max-w-md' : 'max-w-sm'}`}>
          <div className="flex items-center gap-3 lg:hidden">
            <Logo />
            <p className="font-display font-bold tracking-wide">NEXORA IT</p>
          </div>
          <PageHeader
            title="Sign in"
            description={
              quick
                ? 'Choose a role to look around, or use an email and password.'
                : PUBLIC_DEMO
                  ? 'Use a demo account to continue.'
                  : 'Use your work account to continue.'
            }
          />
          {PUBLIC_DEMO && <DemoNotice />}
          {ended && <Alert tone="info">Your session ended. Sign in again.</Alert>}
          {message && <Alert>{message}</Alert>}
          {quick && (
            <>
              <QuickAccess
                accounts={accounts}
                entering={entering}
                disabled={busy || entering !== null}
                onChoose={(role) => void enter(role)}
              />
              <p className="text-muted flex items-center gap-3 text-sm">
                <span aria-hidden="true" className="bg-ink/15 h-px flex-1" />
                or sign in with email
                <span aria-hidden="true" className="bg-ink/15 h-px flex-1" />
              </p>
            </>
          )}
          <form noValidate className="space-y-4" onSubmit={(event) => void submit(event)}>
            <TextField
              label="Email address"
              type="email"
              autoComplete="username"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
            <PasswordField
              label="Password"
              autoComplete="current-password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
            <Button type="submit" busy={busy} className="w-full">
              {busy && <span aria-hidden="true" className="size-4 animate-spin rounded-full border-2 border-white/40 border-t-white" />}
              Sign in
            </Button>
          </form>
          {!quick && (
            <p className="text-muted text-sm">
              {PUBLIC_DEMO
                ? 'Demo account passwords are not published.'
                : 'Forgotten your password? Ask an administrator to reset it.'}
            </p>
          )}
        </div>
      </div>
      <Showcase />
    </div>
  )
}
