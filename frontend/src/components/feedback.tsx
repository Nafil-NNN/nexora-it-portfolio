// Messages and the states of a page: error, alert, empty, loading.

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Button } from './Button.tsx'

const TONES = {
  error: 'bg-danger-tint text-danger-ink border-danger/40',
  info: 'bg-primary-tint text-ink border-primary/30',
  success: 'bg-success-tint text-success-ink border-resolved-ink/30',
}

export function Alert({ tone = 'error', children }: { tone?: keyof typeof TONES; children: ReactNode }) {
  return (
    <div
      role={tone === 'error' ? 'alert' : 'status'}
      className={`rounded-control border px-4 py-3 text-sm font-medium ${tone === 'success' ? 'pop' : 'rise'} ${TONES[tone]}`}
    >
      {tone === 'success' && (
        <svg aria-hidden="true" viewBox="0 0 24 24" className="mr-2 inline-block size-5 align-[-5px]" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
          <path className="draw-check" d="m5 12.5 4.5 4.5L19 7.5" />
        </svg>
      )}
      {children}
    </div>
  )
}

export interface Problem {
  /** The id of the control, if the problem belongs to one. */
  control?: string
  message: string
}

/** Shown above a form. It takes focus when it appears and each entry leads to its control. */
export function ErrorSummary({ problems }: { problems: readonly Problem[] }) {
  const box = useRef<HTMLDivElement>(null)
  const text = problems.map((p) => p.message).join('|')
  useEffect(() => {
    if (text) box.current?.focus()
  }, [text])
  if (problems.length === 0) return null
  return (
    <div
      ref={box}
      role="alert"
      tabIndex={-1}
      aria-labelledby="error-summary-title"
      className="rounded-control bg-danger-tint text-danger-ink border-danger/40 rise border px-4 py-3 text-sm"
    >
      <h2 id="error-summary-title" className="font-semibold">
        There is a problem
      </h2>
      <ul className="mt-1 list-disc pl-5">
        {problems.map((problem) => (
          <li key={`${problem.control ?? ''}:${problem.message}`}>
            {problem.control ? (
              <a
                href={`#${problem.control}`}
                className="underline"
                onClick={(event) => {
                  event.preventDefault()
                  document.getElementById(problem.control!)?.focus()
                }}
              >
                {problem.message}
              </a>
            ) : (
              problem.message
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="rounded-card bg-surface border-control/50 pop border border-dashed px-4 py-12 text-center">
      <p className="font-display text-lg font-semibold">{title}</p>
      {children && <div className="mt-3 flex justify-center gap-2">{children}</div>}
    </div>
  )
}

export function ErrorState({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="space-y-3">
      <Alert>{message}</Alert>
      {onRetry && <Button onClick={onRetry}>Retry</Button>}
    </div>
  )
}

/** A placeholder that appears only when loading takes longer than 300 ms. */
export function Skeleton({ label = 'Loading…' }: { label?: string }) {
  const [shown, setShown] = useState(false)
  useEffect(() => {
    const timer = setTimeout(() => setShown(true), 300)
    return () => clearTimeout(timer)
  }, [])
  return (
    <div role="status">
      {shown && (
        <div className="space-y-3">
          <span className="text-muted">{label}</span>
          <div aria-hidden="true" className="space-y-4">
            <div className="grid gap-4 sm:grid-cols-4">
              {[0, 1, 2, 3].map((card) => (
                <div key={card} className="skeleton rounded-card h-24" />
              ))}
            </div>
            <div className="skeleton rounded-card h-48" />
            <div className="skeleton rounded-control h-4 w-2/3" />
          </div>
        </div>
      )}
    </div>
  )
}
