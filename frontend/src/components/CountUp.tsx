import { useEffect, useState } from 'react'

const DURATION = 800

const still = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

/**
 * A number that counts up when it appears. It always starts from nothing, never from an earlier
 * value, so a number read under another session is never shown on the way to the new one.
 * Assistive technology is given the final value from the start.
 */
export function CountUp({ value }: { value: number }) {
  const [frame, setFrame] = useState<{ value: number; shown: number }>({ value, shown: 0 })

  useEffect(() => {
    if (still() || value === 0) return
    let request = 0
    let started: number | null = null
    const step = (now: number) => {
      started ??= now
      const part = Math.min(1, (now - started) / DURATION)
      setFrame({ value, shown: Math.round(value * (1 - (1 - part) ** 3)) })
      if (part < 1) request = requestAnimationFrame(step)
    }
    request = requestAnimationFrame(step)
    return () => cancelAnimationFrame(request)
  }, [value])

  const shown = still() ? value : frame.value === value ? frame.shown : 0
  if (shown === value) return <>{value}</>
  return (
    <>
      <span aria-hidden="true">{shown}</span>
      <span className="sr-only">{value}</span>
    </>
  )
}
