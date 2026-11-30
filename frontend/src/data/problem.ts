// What to say about a change that did not succeed. What is not known is said, never guessed.

import { ApiError, describeError, type FieldError } from '../api/errors.ts'
import { StaleError } from '../session/stale.ts'
import { BusyError } from '../session/store.ts'

export interface ActionProblem {
  message: string
  code?: string
  fields: FieldError[]
}

/** Null if there is nothing to tell: the answer no longer concerns what is shown. */
export function problemOf(error: unknown): ActionProblem | null {
  if (error instanceof StaleError) {
    return error.changeMayBeSaved
      ? { message: 'It may or may not have been saved. Check before trying again.', fields: [] }
      : null
  }
  if (error instanceof BusyError) {
    return { message: 'Who is signed in is being checked. Nothing was sent.', fields: [] }
  }
  if (error instanceof ApiError) {
    return { message: describeError(error), code: error.code, fields: error.fields }
  }
  return { message: 'Something went wrong.', fields: [] }
}
