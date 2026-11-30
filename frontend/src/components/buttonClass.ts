const VARIANTS = {
  primary: 'bg-primary text-white hover:bg-primary-hover border-primary shadow-sm hover:shadow-lift',
  secondary: 'bg-surface text-ink border-control hover:bg-subtle',
  danger: 'bg-danger text-white border-danger hover:bg-danger-ink shadow-sm',
}

/** Also for links that look like buttons. */
export const buttonClass = (variant: keyof typeof VARIANTS = 'primary') =>
  `rounded-control inline-flex min-h-10 items-center justify-center gap-2 border px-4 py-2 text-sm font-semibold transition-[color,background-color,border-color,box-shadow,scale] duration-150 active:scale-[0.97] disabled:active:scale-100 disabled:opacity-60 aria-disabled:opacity-60 ${VARIANTS[variant]}`
