// A modal built on the native <dialog>: focus stays inside, Escape closes, and focus returns
// to whatever opened it.

import { use, useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { Button } from './Button.tsx'
import { DialogDismiss } from './DialogDismiss.tsx'
import { DismissContext } from './dismiss.ts'
import { FenceContext } from './fence.ts'

/** As long as the closing movement in the stylesheet. */
const CLOSING_MS = 160

export function Dialog({
  title,
  open,
  onClose,
  children,
}: {
  title: string
  open: boolean
  onClose: () => void
  children: ReactNode
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useId()
  const opener = useRef<HTMLElement | null>(null)
  const timer = useRef<number | undefined>(undefined)
  const [closing, setClosing] = useState(false)
  // A modal left open behind a fence would also block the way out of it. It is closed while
  // the session is in doubt and keeps what was typed.
  const shown = open && !use(FenceContext)

  // Whatever else closes or reopens the dialog ends a dismissal under way.
  if (!shown && closing) setClosing(false)

  useEffect(() => {
    const element = dialog.current
    if (!shown || !element) return
    const active = document.activeElement
    if (active instanceof HTMLElement && active !== document.body) opener.current = active
    element.showModal()
    return () => {
      window.clearTimeout(timer.current)
      timer.current = undefined
      element.close()
      if (opener.current?.isConnected) opener.current.focus()
    }
  }, [shown])

  /** The user asked to close: move out first. Only this way of closing is animated. */
  function dismiss() {
    if (timer.current !== undefined) return
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      onClose()
      return
    }
    setClosing(true)
    timer.current = window.setTimeout(() => {
      timer.current = undefined
      setClosing(false)
      onClose()
    }, CLOSING_MS)
  }

  if (!open) return null
  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      data-closing={closing || undefined}
      onCancel={(event) => {
        event.preventDefault()
        dismiss()
      }}
      className="dialog rounded-card bg-surface text-ink shadow-dialog backdrop:bg-bar/60 m-auto w-[min(32rem,calc(100%-2rem))] p-6 backdrop:backdrop-blur-sm"
    >
      <h2 id={heading} className="text-lg font-semibold">
        {title}
      </h2>
      <div className="mt-3 space-y-4">
        <DismissContext value={dismiss}>{children}</DismissContext>
      </div>
    </dialog>
  )
}

export function ConfirmDialog({
  title,
  open,
  confirmLabel,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
  children,
}: {
  title: string
  open: boolean
  confirmLabel: string
  danger?: boolean
  busy?: boolean
  onConfirm: () => void
  onCancel: () => void
  children: ReactNode
}) {
  return (
    <Dialog title={title} open={open} onClose={onCancel}>
      {children}
      <div className="flex flex-wrap justify-end gap-2">
        <DialogDismiss>Cancel</DialogDismiss>
        <Button variant={danger ? 'danger' : 'primary'} busy={busy} onClick={onConfirm}>
          {confirmLabel}
        </Button>
      </div>
    </Dialog>
  )
}
