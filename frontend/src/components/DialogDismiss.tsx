import { use, type ReactNode } from 'react'
import { Button } from './Button.tsx'
import { DismissContext } from './dismiss.ts'

/** The button of a dialog that leaves everything as it is. */
export function DialogDismiss({ children }: { children: ReactNode }) {
  const dismiss = use(DismissContext)
  return (
    <Button variant="secondary" onClick={dismiss}>
      {children}
    </Button>
  )
}
