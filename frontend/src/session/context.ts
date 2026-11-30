import { createContext, use, useSyncExternalStore } from 'react'
import type { SessionState, SessionStore } from './store.ts'

export const SessionContext = createContext<SessionStore | null>(null)

/** A sign-out that was refused or not confirmed. Dropped when the account or role changes. */
export interface SignOutProblem {
  error: unknown
}

/** Kept above the pages: the account shown may be replaced before there is anything to say. */
export const SignOutProblemContext = createContext<
  readonly [SignOutProblem | null, (problem: SignOutProblem | null) => void]
>([null, () => {}])

export function useSessionStore(): SessionStore {
  const store = use(SessionContext)
  if (!store) throw new Error('SessionProvider is missing')
  return store
}

export function useSession(): SessionState {
  const store = useSessionStore()
  return useSyncExternalStore(store.subscribe, store.getState)
}
