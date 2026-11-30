// Form controls. Every one has a visible label; hints and errors are linked to the control.
// No maxlength is used: the browser counts differently from the API.

import { useId, useState, type ComponentProps, type ReactNode } from 'react'
import { characterCount } from '../lib/text.ts'
import { Button } from './Button.tsx'

interface Common {
  label: string
  hint?: ReactNode
  error?: string
}

const CONTROL =
  'rounded-control bg-surface w-full border px-3.5 py-2.5 text-base aria-invalid:border-danger border-control shadow-xs transition-[border-color,box-shadow] duration-150 focus:border-primary focus:shadow-[0_0_0_4px_rgb(67_56_202/0.12)]'

function describedBy(id: string, hint: unknown, error: unknown): string | undefined {
  return [hint ? `${id}-hint` : '', error ? `${id}-error` : ''].join(' ').trim() || undefined
}

function Field({ id, label, hint, error, children }: Common & { id: string; children: ReactNode }) {
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="block text-sm font-semibold">
        {label}
      </label>
      {children}
      {hint && (
        <p id={`${id}-hint`} className="text-muted text-sm">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="text-danger-ink text-sm font-medium">
          {error}
        </p>
      )}
    </div>
  )
}

export function TextField({ label, hint, error, id: given, ...input }: Common & ComponentProps<'input'>) {
  const generated = useId()
  const id = given ?? generated
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <input
        {...input}
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
        className={CONTROL}
      />
    </Field>
  )
}

type PasswordProps = Common & Omit<ComponentProps<'input'>, 'type'>

export function PasswordField({ label, hint, error, id: given, ...input }: PasswordProps) {
  const generated = useId()
  const id = given ?? generated
  const [shown, setShown] = useState(false)
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <div className="flex gap-2">
        <input
          {...input}
          id={id}
          type={shown ? 'text' : 'password'}
          spellCheck={false}
          autoCapitalize="none"
          aria-invalid={error ? true : undefined}
          aria-describedby={describedBy(id, hint, error)}
          className={CONTROL}
        />
        <Button variant="secondary" aria-pressed={shown} aria-controls={id} onClick={() => setShown(!shown)}>
          Show<span className="sr-only"> {label}</span>
        </Button>
      </div>
    </Field>
  )
}

type AreaProps = Common &
  Omit<ComponentProps<'textarea'>, 'value' | 'onChange'> & {
    value: string
    onChange: (value: string) => void
    maximum: number
  }

export function TextArea({ label, hint, error, id: given, value, onChange, maximum, ...area }: AreaProps) {
  const generated = useId()
  const id = given ?? generated
  const count = characterCount(value)
  const counter = (
    <>
      {hint}
      {hint ? ' ' : ''}
      <span className={count > maximum ? 'text-danger-ink font-medium' : ''}>
        {count} / {maximum} characters{count > maximum ? ' (too long)' : ''}
      </span>
    </>
  )
  return (
    <Field id={id} label={label} hint={counter} error={error}>
      <textarea
        rows={5}
        {...area}
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        dir="auto"
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(id, true, error)}
        className={CONTROL}
      />
    </Field>
  )
}

type SelectProps = Common &
  ComponentProps<'select'> & { options: readonly { value: string; label: string }[] }

export function SelectField({ label, hint, error, id: given, options, ...select }: SelectProps) {
  const generated = useId()
  const id = given ?? generated
  return (
    <Field id={id} label={label} hint={hint} error={error}>
      <select
        {...select}
        id={id}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy(id, hint, error)}
        className={CONTROL}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </Field>
  )
}
