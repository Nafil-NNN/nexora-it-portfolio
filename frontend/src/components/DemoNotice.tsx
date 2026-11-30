// What a visitor to the public demonstration is told. Shown only in that build.

import type { ReactNode } from 'react'

const BOX = 'rounded-control border px-4 py-3 text-sm border-primary/30 bg-primary-tint text-ink'

export function DemoNotice() {
  return (
    <p role="note" className={BOX}>
      <strong>Public demonstration.</strong> Do not enter personal or confidential information:
      other visitors can read what you type. The data is synthetic and may be reset at any time.
    </p>
  )
}

/** Why a control is turned off here. */
export function DemoRestriction({ children }: { children: ReactNode }) {
  return <p className={`${BOX} font-medium`}>{children}</p>
}
