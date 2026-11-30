// Answers that no longer apply are dropped, never shown.

/** The answer belongs to an earlier account, session or request. Callers ignore it. */
export class StaleError extends Error {
  /** True if it answered a change, which may therefore have been saved. */
  readonly changeMayBeSaved: boolean

  constructor(changeMayBeSaved = false) {
    super('The answer no longer applies')
    this.name = 'StaleError'
    this.changeMayBeSaved = changeMayBeSaved
  }
}

/** For reads: starting a new one cancels the previous one and discards its answer. */
export function latestOnly() {
  let current: AbortController | null = null

  return {
    async run<Result>(task: (signal: AbortSignal) => Promise<Result>): Promise<Result> {
      current?.abort()
      const mine = new AbortController()
      current = mine
      try {
        const result = await task(mine.signal)
        if (current !== mine) throw new StaleError()
        return result
      } catch (error) {
        if (current !== mine) throw new StaleError()
        throw error
      }
    },
    cancel(): void {
      current?.abort()
      current = null
    },
  }
}
