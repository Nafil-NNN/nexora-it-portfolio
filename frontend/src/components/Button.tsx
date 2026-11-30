import type { ComponentProps } from 'react'
import { buttonClass } from './buttonClass.ts'

type Props = ComponentProps<'button'> & {
  variant?: 'primary' | 'secondary' | 'danger'
  /** A request is running: the button stays focusable but does nothing. */
  busy?: boolean
}

export function Button({ variant = 'primary', busy = false, className = '', onClick, type = 'button', ...rest }: Props) {
  return (
    <button
      {...rest}
      type={type}
      aria-disabled={busy || undefined}
      onClick={(event) => {
        if (busy) event.preventDefault()
        else onClick?.(event)
      }}
      className={`${buttonClass(variant)} ${className}`}
    />
  )
}
