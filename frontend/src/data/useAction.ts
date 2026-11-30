// One change made by the user. It is sent once and never again by itself.

import { useRef, useState } from 'react'
import type { Operation } from '../api/operations.ts'
import { useSessionStore } from '../session/context.ts'
import { problemOf, type ActionProblem } from './problem.ts'

export function useAction() {
  const store = useSessionStore()
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<ActionProblem | null>(null)
  const running = useRef(false)

  /** Resolves to the answer, or to null if there is none to act on. */
  async function run<Value>(operation: Operation<Value>): Promise<{ value: Value } | null> {
    if (running.current) return null
    running.current = true
    setBusy(true)
    setProblem(null)
    try {
      return { value: await store.call(operation) }
    } catch (error) {
      setProblem(problemOf(error))
      return null
    } finally {
      running.current = false
      setBusy(false)
    }
  }

  return { busy, problem, run, clear: () => setProblem(null) }
}
