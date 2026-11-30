// The states of something read from the API, shown the same way on every screen.

import type { ReactNode } from 'react'
import { ApiError, describeError, isRefusal } from '../api/errors.ts'
import type { Resource } from '../data/useResource.ts'
import { Button } from './Button.tsx'
import { EmptyState, ErrorState, Skeleton } from './feedback.tsx'
import { RefreshIcon, ShieldIcon } from './icons.tsx'

export function ResourceView<Data>({
  resource,
  children,
}: {
  resource: Resource<Data>
  children: (data: Data, refreshing: boolean) => ReactNode
}) {
  if (resource.status === 'ready') return <>{children(resource.data, false)}</>
  if (resource.status === 'loading') {
    return resource.previous !== undefined ? (
      <div aria-busy="true">{children(resource.previous, true)}</div>
    ) : (
      <Skeleton />
    )
  }
  if (resource.status === 'stale') {
    return (
      <section className="card rise flex flex-col items-center gap-3 px-6 py-12 text-center">
        <span className="bg-primary-tint text-primary rounded-full p-3">
          <ShieldIcon className="size-6" />
        </span>
        <h2 className="text-lg font-semibold">Your session was renewed</h2>
        <p className="text-muted max-w-md text-sm">
          What was shown here was read under an earlier sign-in, so it has been cleared.
        </p>
        <Button onClick={resource.reload}>
          <RefreshIcon className="size-4" />
          Load again
        </Button>
      </section>
    )
  }
  const { error } = resource
  if (isRefusal(error, 404, 'NOT_FOUND')) {
    return <EmptyState title="Not found, or not yours to see" />
  }
  return (
    <ErrorState
      message={error instanceof ApiError ? describeError(error) : 'Something went wrong.'}
      onRetry={resource.reload}
    />
  )
}
