import { useEffect, useState, type ReactNode } from 'react'
import { createSend } from '../api/client.ts'
import { SessionContext, SignOutProblemContext, type SignOutProblem } from './context.ts'
import { ownerOf, SessionStore, type TabChannel } from './store.ts'

const CHANNEL = 'nexora-session'

function browserChannel(): TabChannel & { close(): void } {
  const channel = new BroadcastChannel(CHANNEL)
  return {
    announce: () => channel.postMessage('changed'),
    listen: (onChange) => {
      channel.addEventListener('message', onChange)
      return () => channel.removeEventListener('message', onChange)
    },
    close: () => channel.close(),
  }
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [store] = useState(() => new SessionStore(createSend()))
  const problem = useState<SignOutProblem | null>(null)
  const setProblem = problem[1]

  // Nothing said to one account or role is shown to another, or after signing out.
  useEffect(() => {
    let shown = ownerOf(store.getState())
    return store.subscribe(() => {
      const now = ownerOf(store.getState())
      if (now !== shown || now === null) setProblem(null)
      shown = now
    })
  }, [store, setProblem])

  useEffect(() => {
    const channel = browserChannel()
    const disconnect = store.connect(channel)
    const visible = () => {
      if (document.visibilityState === 'visible') void store.revisit()
    }
    document.addEventListener('visibilitychange', visible)
    void store.refresh()
    return () => {
      document.removeEventListener('visibilitychange', visible)
      disconnect()
      channel.close()
    }
  }, [store])

  return (
    <SessionContext value={store}>
      <SignOutProblemContext value={problem}>{children}</SignOutProblemContext>
    </SessionContext>
  )
}
