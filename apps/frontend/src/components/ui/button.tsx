import type { ComponentProps } from 'react'

// Native button using the shadcn/ui component convention and local design tokens.
export function Button({ className = '', ...props }: ComponentProps<'button'>) {
  return <button type="button" data-slot="button"
    className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-lg border px-4
      text-sm font-medium transition-colors focus-visible:outline-offset-4 disabled:opacity-60
      ${className}`} {...props} />
}
