// One-click entry to the public demonstration, one card for each role the API offers.

import type { DemoAccount, Role } from '../api/types.ts'
import { ArrowRightIcon, PlusIcon, ShieldIcon, TicketIcon } from './icons.tsx'

const CARDS: Record<Role, { title: string; text: string; Icon: typeof ShieldIcon; tone: string }> = {
  admin: {
    title: 'Administrator',
    text: 'See every ticket, assign work and close it. Accounts are view-only.',
    Icon: ShieldIcon,
    tone: 'from-indigo-500 to-violet-700',
  },
  it_support: {
    title: 'IT Support',
    text: 'Work your assigned queue: start, resolve and reopen tickets.',
    Icon: TicketIcon,
    tone: 'from-sky-600 to-blue-800',
  },
  employee: {
    title: 'Employee',
    text: 'Raise a request and follow it through to resolution.',
    Icon: PlusIcon,
    tone: 'from-emerald-600 to-teal-800',
  },
}

export function QuickAccess({
  accounts,
  entering,
  disabled,
  onChoose,
}: {
  accounts: DemoAccount[]
  /** The role being signed in to, if any. */
  entering: Role | null
  disabled: boolean
  onChoose: (role: Role) => void
}) {
  return (
    <section aria-labelledby="quick-access" className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <h2 id="quick-access" className="font-display text-base font-bold">
          Explore the demo
        </h2>
        <p className="text-muted text-sm">One click, no password</p>
      </div>
      <ul className="space-y-2.5">
        {accounts.map(({ role, full_name: name }, index) => {
          const { title, text, Icon, tone } = CARDS[role]
          const busy = entering === role
          return (
            <li key={role} className="rise" style={{ animationDelay: `${120 + index * 90}ms` }}>
              <button
                type="button"
                disabled={disabled}
                aria-busy={busy}
                onClick={() => onChoose(role)}
                className="card group hover:border-primary flex w-full items-center gap-3.5 p-3.5 text-left transition duration-200 enabled:hover:-translate-y-0.5 enabled:hover:shadow-lg enabled:active:translate-y-0 disabled:cursor-wait disabled:opacity-60 aria-busy:opacity-100 motion-reduce:transition-none motion-reduce:enabled:hover:translate-y-0"
              >
                <span
                  className={`rounded-control bg-linear-to-br p-2.5 text-white shadow-sm transition-transform duration-200 group-enabled:group-hover:scale-110 motion-reduce:transform-none ${tone}`}
                >
                  <Icon />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block font-semibold">
                    {busy ? 'Opening ' : 'Enter as '}
                    {title}
                  </span>
                  <span className="text-muted block text-sm">{text}</span>
                  <span className="sr-only">Signs in as {name}.</span>
                </span>
                {busy ? (
                  <span aria-hidden="true" className="border-primary/30 border-t-primary size-5 shrink-0 animate-spin rounded-full border-2" />
                ) : (
                  <span className="text-primary transition-transform duration-200 group-enabled:group-hover:translate-x-1 motion-reduce:transform-none">
                    <ArrowRightIcon />
                  </span>
                )}
              </button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
