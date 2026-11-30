// The rules of data on screen, kept apart from React so that they can be tested.
//
// Data belongs to one session (`epoch`). Under a later session it is never shown and is thrown
// away, and it is not read again until the user asks (no replay). Another account or role gets
// fresh pages altogether, so nothing here has to tell accounts apart.

export interface Anchor {
  /** What is being read; a change is the user asking for something else. */
  key: string
  /** The session under which it was asked for. */
  epoch: number
  attempt: number
}

export interface Result<Data> {
  key: string
  epoch: number
  data?: Data
  error?: unknown
}

export type View<Data> =
  /** `previous` is what was shown for the same session while something else is being read. */
  | { status: 'loading'; previous?: Data }
  | { status: 'ready'; data: Data }
  | { status: 'error'; error: unknown }
  /** The session was renewed: what had been read is gone until the user asks again. */
  | { status: 'stale' }

export function viewOf<Data>(anchor: Anchor, epoch: number, result: Result<Data> | null): View<Data> {
  if (anchor.epoch !== epoch) return { status: 'stale' }
  // Only ever what was read under this session.
  const current = result && result.epoch === epoch ? result : null
  if (!current || current.key !== anchor.key) return { status: 'loading', previous: current?.data }
  if (current.error !== undefined) return { status: 'error', error: current.error }
  return current.data === undefined ? { status: 'loading' } : { status: 'ready', data: current.data }
}
