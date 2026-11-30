import { useEffect, useRef, type ReactNode } from 'react'
import { useLocation } from 'react-router'

/** The one h1 of a page. Sets the document title and takes focus after a navigation. */
export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string
  description?: ReactNode
  actions?: ReactNode
}) {
  const heading = useRef<HTMLHeadingElement>(null)
  const location = useLocation()

  useEffect(() => {
    document.title = `${title} · NEXORA IT`
    // 'default' is the page first loaded: focus is left where the browser put it.
    if (location.key !== 'default') heading.current?.focus()
  }, [title, location.key])

  return (
    <div className="flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        <h1 ref={heading} tabIndex={-1} className="text-2xl font-bold outline-none! sm:text-3xl">
          {title}
        </h1>
        {description && <p className="text-muted mt-1">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  )
}
