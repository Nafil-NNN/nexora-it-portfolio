// One error type for every failed request.

export interface FieldError {
  field: string
  message: string
}

/** Codes made by the client when there is no usable answer from the API. */
export type ClientCode = 'NETWORK' | 'TIMEOUT' | 'ABORTED' | 'BAD_RESPONSE'

export class ApiError extends Error {
  readonly status: number | null
  readonly code: string
  readonly fields: FieldError[]
  readonly retryAfter: number | null
  /** A change that may or may not have been saved. It is never sent again automatically. */
  readonly uncertain: boolean

  constructor(options: {
    code: string
    message: string
    status?: number | null
    fields?: FieldError[]
    retryAfter?: number | null
    uncertain?: boolean
  }) {
    super(options.message)
    this.name = 'ApiError'
    this.code = options.code
    this.status = options.status ?? null
    this.fields = options.fields ?? []
    this.retryAfter = options.retryAfter ?? null
    this.uncertain = options.uncertain ?? false
  }
}

/**
 * The API's own refusal: the documented status together with its code. The same code with
 * another status, or in an uncertain answer, is not treated as that refusal.
 */
export function isRefusal(error: unknown, status: number, code: string): boolean {
  return error instanceof ApiError && !error.uncertain && error.status === status && error.code === code
}

const VALIDATOR_PREFIX = /^Value error, /

/** The API's single error shape, or null if the body is something else. */
export function parseErrorBody(
  body: unknown,
): { code: string; message: string; fields: FieldError[] } | null {
  const error = (body as { error?: unknown } | null)?.error as
    | { code?: unknown; message?: unknown; details?: unknown }
    | undefined
  if (!error || typeof error.code !== 'string' || typeof error.message !== 'string') return null
  const fields = (Array.isArray(error.details) ? error.details : []).flatMap((item: unknown) => {
    const detail = item as { field?: unknown; message?: unknown } | null
    return typeof detail?.field === 'string' && typeof detail.message === 'string'
      ? [{ field: detail.field, message: detail.message.replace(VALIDATOR_PREFIX, '') }]
      : []
  })
  return { code: error.code, message: error.message, fields }
}

/** Retry-After in whole seconds, as the API sends it; anything else is ignored. */
export function parseRetryAfter(value: string | null): number | null {
  return value !== null && /^\d{1,7}$/.test(value) ? Number(value) : null
}

export function waitText(seconds: number): string {
  if (seconds < 60) return `${seconds} second${seconds === 1 ? '' : 's'}`
  const minutes = Math.ceil(seconds / 60)
  return `${minutes} minute${minutes === 1 ? '' : 's'}`
}

/** What to tell the user. */
export function describeError(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Something went wrong.'
  if (error.uncertain) return 'It may or may not have been saved. Check before trying again.'
  if (error.code === 'RATE_LIMITED') {
    return error.retryAfter === null
      ? 'Too many attempts. Try again later.'
      : `Too many attempts. Try again in ${waitText(error.retryAfter)}.`
  }
  if (error.code === 'CONCURRENT_UPDATE') return 'The service is busy. Try again.'
  if (error.code === 'SESSION_MISMATCH') return 'Your session changed, so nothing was done. Try again.'
  if (error.code === 'CSRF_FAILED') return 'The request was refused and nothing was done. Try again.'
  if (
    error.status === null ||
    error.code === 'BAD_RESPONSE' ||
    error.code === 'INTERNAL_ERROR'
  ) {
    return 'Something went wrong.'
  }
  return error.message
}
