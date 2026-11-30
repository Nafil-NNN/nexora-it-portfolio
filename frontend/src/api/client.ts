// The one function that talks to the API: same origin only, no retries, no logging.

import { ApiError, parseErrorBody, parseRetryAfter, type ClientCode } from './errors.ts'
import type { Operation } from './operations.ts'
import { isObject } from './validate.ts'

export const TIMEOUT_MS = 15_000

export interface SendOptions {
  /** Sent only with changes made by a signed-in user. */
  csrfToken?: string
  /** Sent with every operation that is not unbound, reads included. */
  sessionRef?: string
  signal?: AbortSignal
}

export type Send = <Result>(operation: Operation<Result>, options?: SendOptions) => Promise<Result>

function checkPath(path: string): void {
  // Only a path on this origin under the API, so a token can never be sent elsewhere.
  if (!path.startsWith('/api/v1/') || /\.\.|\\|\/\/|#|%2e|%2f|%5c/i.test(path.split('?')[0])) {
    throw new Error('Not an API path')
  }
}

export function createSend(fetchImpl?: typeof fetch): Send {
  return async function send<Result>(
    operation: Operation<Result>,
    { csrfToken, sessionRef, signal }: SendOptions = {},
  ): Promise<Result> {
    checkPath(operation.path)
    const changes = operation.method !== 'GET'
    const headers: Record<string, string> = { Accept: 'application/json' }
    if (operation.body !== undefined) headers['Content-Type'] = 'application/json'
    if (changes && csrfToken !== undefined) headers['X-CSRF-Token'] = csrfToken
    if (!operation.unbound && sessionRef !== undefined) headers['X-Session-Ref'] = sessionRef

    const controller = new AbortController()
    let timedOut = false
    const timer = setTimeout(() => {
      timedOut = true
      controller.abort()
    }, TIMEOUT_MS)
    const cancel = () => controller.abort()
    signal?.addEventListener('abort', cancel)
    if (signal?.aborted) cancel()

    // Without a usable answer, a change may have been made.
    const unanswered = (code: ClientCode, status: number | null = null) =>
      new ApiError({ code, status, message: 'No usable answer from the server', uncertain: changes })

    try {
      let response: Response
      let text: string
      try {
        // A request cancelled before it started was never sent, so nothing is uncertain.
        if (controller.signal.aborted) {
          throw new ApiError({ code: 'ABORTED', message: 'The request was cancelled' })
        }
        response = await (fetchImpl ?? fetch)(operation.path, {
          method: operation.method,
          headers,
          body: operation.body === undefined ? undefined : JSON.stringify(operation.body),
          credentials: 'same-origin',
          mode: 'same-origin',
          redirect: 'error',
          cache: 'no-store',
          signal: controller.signal,
        })
        text = await response.text()
      } catch (error) {
        if (error instanceof ApiError) throw error
        throw unanswered(timedOut ? 'TIMEOUT' : signal?.aborted ? 'ABORTED' : 'NETWORK')
      }

      // Success is only the documented status with the expected content. Anything else says
      // nothing about what happened.
      if (response.ok && response.status !== operation.status) {
        throw unanswered('BAD_RESPONSE', response.status)
      }
      if (response.ok && operation.status === 204) return undefined as Result
      let body: unknown
      try {
        body = JSON.parse(text)
      } catch {
        throw unanswered('BAD_RESPONSE', response.status)
      }
      if (response.ok) {
        if (!isObject(body) || (operation.accepts && !operation.accepts(body))) {
          throw unanswered('BAD_RESPONSE', response.status)
        }
        return body as Result
      }
      const parsed = parseErrorBody(body)
      if (!parsed) throw unanswered('BAD_RESPONSE', response.status)
      throw new ApiError({
        ...parsed,
        status: response.status,
        retryAfter: parseRetryAfter(response.headers.get('Retry-After')),
        // A server failure does not say whether the change was kept.
        uncertain: changes && response.status >= 500,
      })
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', cancel)
    }
  }
}
