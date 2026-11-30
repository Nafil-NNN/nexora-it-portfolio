// Reading data for a screen, under the rules in resource.ts.

import { useCallback, useEffect, useRef, useState } from 'react'
import type { Operation } from '../api/operations.ts'
import { useSession, useSessionStore } from '../session/context.ts'
import { StaleError } from '../session/stale.ts'
import { BusyError } from '../session/store.ts'
import { viewOf, type Anchor, type Result, type View } from './resource.ts'

export type Get = <Value>(operation: Operation<Value>) => Promise<Value>

export type Resource<Data> = View<Data> & {
  /** Read afresh, because the user asked. */
  reload: () => void
  /** Show the answer of a change, if the session it was made under is still in use. */
  replace: (data: Data) => void
}

/** `key` must name everything `load` reads. */
export function useResource<Data>(key: string, load: (get: Get) => Promise<Data>): Resource<Data> {
  const store = useSessionStore()
  const session = useSession()
  const epoch = 'epoch' in session ? session.epoch : -1
  const confirmed = 'check' in session && session.check === 'confirmed'
  const [anchor, setAnchor] = useState<Anchor>({ key, epoch, attempt: 0 })
  const [result, setResult] = useState<Result<Data> | null>(null)
  const loader = useRef(load)
  const failed = useRef<Anchor | null>(null)

  // Something else is wanted: that is a new request of the user, under the present session.
  if (anchor.key !== key) setAnchor({ key, epoch, attempt: 0 })
  // Read under an earlier session: gone, not merely hidden.
  if (result && result.epoch !== epoch) setResult(null)

  useEffect(() => {
    loader.current = load
  })

  useEffect(() => {
    // Not while the session is in doubt, not under a later session, and not again by itself
    // after a failure. A check of the same session reads afresh, as a page load would.
    if (!confirmed || anchor.epoch !== epoch || failed.current === anchor) return
    const controller = new AbortController()
    const get: Get = (operation) => store.call(operation, { signal: controller.signal })
    loader.current(get).then(
      (data) => {
        if (!controller.signal.aborted) setResult({ key: anchor.key, epoch: anchor.epoch, data })
      },
      (error: unknown) => {
        // Dropped, or refused as busy: the next confirmed check reads again.
        if (controller.signal.aborted || error instanceof StaleError || error instanceof BusyError) return
        failed.current = anchor
        setResult({ key: anchor.key, epoch: anchor.epoch, error })
      },
    )
    return () => controller.abort()
  }, [store, anchor, confirmed, epoch])

  const reload = useCallback(() => {
    setResult(null)
    setAnchor((previous) => ({ key: previous.key, epoch, attempt: previous.attempt + 1 }))
  }, [epoch])

  const replace = useCallback(
    (data: Data) => {
      const now = store.getState()
      if ('epoch' in now && now.epoch === epoch) setResult({ key, epoch, data })
    },
    [store, key, epoch],
  )

  return { ...viewOf(anchor, epoch, result), reload, replace }
}
